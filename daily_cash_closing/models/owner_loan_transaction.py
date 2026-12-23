from odoo import Command, api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError


class OwnerLoanTransaction(models.Model):
    _name = "daily.owner.loan.transaction"
    _description = "Owner Loan Transaction"
    _order = "date desc, id desc"
    _rec_name = "reference"

    reference = fields.Char(required=True)
    date = fields.Date(required=True, default=fields.Date.context_today)
    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related="company_id.currency_id")
    line_ids = fields.One2many("daily.owner.loan.line", "loan_id", string="Journal Lines", copy=True)
    journal_ids = fields.Many2many("account.journal", compute="_compute_journals")

    owner_id = fields.Many2one("res.partner", string="Owner", required=True)
    loan_account_id = fields.Many2one("account.account", string="Due to Owner Account", required=True)
    direction = fields.Selection([
        ("funding", "Owner Funding"),
        ("repayment", "Repayment to Owner"),
    ], required=True, default="funding")
    amount = fields.Monetary(string="Total Amount", compute="_compute_amount", store=True)
    state = fields.Selection([("draft", "Draft"), ("posted", "Posted")], default="draft", required=True)

    @api.depends("line_ids.journal_id")
    def _compute_journals(self):
        for loan in self:
            loan.journal_ids = loan.line_ids.journal_id

    @api.depends("line_ids.amount")
    def _compute_amount(self):
        for loan in self:
            loan.amount = sum(loan.line_ids.mapped("amount"))

    @api.constrains("line_ids", "loan_account_id", "company_id")
    def _check_loan_configuration(self):
        for record in self:
            if not record.line_ids:
                raise ValidationError(_("Add at least one journal line."))
            record.line_ids._check_allocation()
            if record.loan_account_id.account_type not in ("liability_current", "liability_non_current"):
                raise ValidationError(_("Due to Owner must be a liability account."))
            if record.company_id not in record.loan_account_id.company_ids:
                raise ValidationError(_("Due to Owner account must belong to the transaction company."))

    @api.model_create_multi
    def create(self, vals_list):
        if any(vals.get("state", "draft") != "draft" or not vals.get("line_ids") or "amount" in vals for vals in vals_list):
            raise UserError(_("Create a draft loan with at least one journal line."))
        return super().create(vals_list)

    def action_post(self):
        if not self.env.user.has_group("account.group_account_user"):
            raise AccessError(_("Accounting access is required to post owner loans."))
        with self.env.cr.savepoint():
            for record in self:
                if record.state != "draft":
                    raise UserError(_("Only draft owner loans can be posted."))
                record._check_loan_configuration()
                record.line_ids._post_entries()
                super(OwnerLoanTransaction, record).write({"state": "posted"})

    def write(self, vals):
        if any(record.state == "posted" for record in self):
            raise UserError(_("Posted owner loan transactions cannot be edited."))
        if "state" in vals or "amount" in vals:
            raise UserError(_("Use Post to finalize an owner loan transaction."))
        return super().write(vals)

    def unlink(self):
        if any(record.state == "posted" for record in self):
            raise UserError(_("Posted owner loan transactions cannot be deleted."))
        return super().unlink()


class OwnerLoanLine(models.Model):
    _name = "daily.owner.loan.line"
    _description = "Owner Loan Journal Allocation"
    _rec_name = "journal_id"

    loan_id = fields.Many2one("daily.owner.loan.transaction", required=True, ondelete="cascade", index=True)
    company_id = fields.Many2one(related="loan_id.company_id", store=True)
    currency_id = fields.Many2one(related="loan_id.currency_id")
    journal_id = fields.Many2one("account.journal", required=True, ondelete="restrict")
    amount = fields.Monetary(required=True)
    move_id = fields.Many2one("account.move", readonly=True, copy=False, ondelete="restrict")

    _sql_constraints = [
        ("unique_journal", "unique(loan_id, journal_id)", "Use each journal only once per loan."),
        ("positive_amount", "CHECK(amount > 0)", "Amount must be positive."),
    ]

    @api.constrains("journal_id", "amount", "loan_id")
    def _check_allocation(self):
        for line in self:
            company = line.loan_id.company_id
            journal = line.journal_id
            if company.currency_id.compare_amounts(line.amount, 0) <= 0:
                raise ValidationError(_("Amount must be positive."))
            if journal.company_id != company or journal.type not in ("cash", "bank"):
                raise ValidationError(_("Choose a cash or bank journal in the transaction company."))
            if journal.currency_id and journal.currency_id != company.currency_id:
                raise ValidationError(_("Use company-currency journals only."))

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        if lines.move_id or any(line.loan_id.state != "draft" for line in lines):
            raise UserError(_("Only draft loans can receive new journal lines without entries."))
        return lines

    def _check_draft(self):
        if any(line.loan_id.state != "draft" or line.move_id for line in self):
            raise UserError(_("Posted loan lines cannot be changed."))

    def write(self, vals):
        self._check_draft()
        if "loan_id" in vals or "move_id" in vals:
            raise UserError(_("Loan and journal entry links cannot be changed."))
        return super().write(vals)

    def unlink(self):
        self._check_draft()
        loans = self.loan_id
        result = super().unlink()
        loans._check_loan_configuration()
        return result

    def _post_entries(self):
        self._check_draft()
        for line in self:
            record = line.loan_id
            cash_account = line.journal_id.default_account_id
            if not cash_account or cash_account.account_type != "asset_cash":
                raise UserError(_("Configure a cash/bank account on the selected journal."))
            funding = record.direction == "funding"
            move = self.env["account.move"].with_company(record.company_id).create({
                "move_type": "entry",
                "journal_id": line.journal_id.id,
                "date": record.date,
                "ref": record.reference,
                "line_ids": [
                    Command.create({
                        "name": record.reference,
                        "account_id": cash_account.id,
                        "partner_id": record.owner_id.id,
                        "debit": line.amount if funding else 0.0,
                        "credit": 0.0 if funding else line.amount,
                    }),
                    Command.create({
                        "name": record.reference,
                        "account_id": record.loan_account_id.id,
                        "partner_id": record.owner_id.id,
                        "debit": 0.0 if funding else line.amount,
                        "credit": line.amount if funding else 0.0,
                    }),
                ],
            })
            move.action_post()
            super(OwnerLoanLine, line).write({"move_id": move.id})
