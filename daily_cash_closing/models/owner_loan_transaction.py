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
    journal_id = fields.Many2one("account.journal", required=True, domain="[('type', 'in', ('cash', 'bank')), ('company_id', '=', company_id)]")
    owner_id = fields.Many2one("res.partner", string="Owner", required=True)
    loan_account_id = fields.Many2one("account.account", string="Due to Owner Account", required=True)
    direction = fields.Selection([
        ("funding", "Owner Funding"),
        ("repayment", "Repayment to Owner"),
    ], required=True, default="funding")
    amount = fields.Monetary(required=True, currency_field="currency_id")
    move_id = fields.Many2one("account.move", readonly=True, copy=False)
    state = fields.Selection([("draft", "Draft"), ("posted", "Posted")], default="draft", required=True)

    @api.constrains("journal_id", "loan_account_id", "company_id", "amount")
    def _check_loan_configuration(self):
        for record in self:
            if record.amount <= 0:
                raise ValidationError(_("Amount must be positive."))
            if record.journal_id.company_id != record.company_id or record.journal_id.type not in ("cash", "bank"):
                raise ValidationError(_("Choose a cash or bank journal in the transaction company."))
            if record.journal_id.currency_id and record.journal_id.currency_id != record.company_id.currency_id:
                raise ValidationError(_("This report currently supports company-currency journals only."))
            if record.loan_account_id.account_type not in ("liability_current", "liability_non_current"):
                raise ValidationError(_("Due to Owner must be a liability account."))
            if record.company_id not in record.loan_account_id.company_ids:
                raise ValidationError(_("Due to Owner account must belong to the transaction company."))

    @api.model_create_multi
    def create(self, vals_list):
        if any(vals.get("state", "draft") != "draft" or vals.get("move_id") for vals in vals_list):
            raise UserError(_("Create the owner loan as draft, then use Post."))
        return super().create(vals_list)

    def action_post(self):
        if not self.env.user.has_group("account.group_account_user"):
            raise AccessError(_("Accounting access is required to post owner loans."))
        for record in self:
            if record.state != "draft":
                raise UserError(_("Only draft owner loans can be posted."))
            cash_account = record.journal_id.default_account_id
            if not cash_account or cash_account.account_type != "asset_cash":
                raise UserError(_("Configure a cash/bank account on the selected journal."))
            funding = record.direction == "funding"
            move = self.env["account.move"].with_company(record.company_id).create({
                "move_type": "entry",
                "journal_id": record.journal_id.id,
                "date": record.date,
                "ref": record.reference,
                "line_ids": [
                    Command.create({
                        "name": record.reference,
                        "account_id": cash_account.id,
                        "partner_id": record.owner_id.id,
                        "debit": record.amount if funding else 0.0,
                        "credit": 0.0 if funding else record.amount,
                    }),
                    Command.create({
                        "name": record.reference,
                        "account_id": record.loan_account_id.id,
                        "partner_id": record.owner_id.id,
                        "debit": 0.0 if funding else record.amount,
                        "credit": record.amount if funding else 0.0,
                    }),
                ],
            })
            move.action_post()
            super(OwnerLoanTransaction, record).write({"move_id": move.id, "state": "posted"})

    def write(self, vals):
        if any(record.state == "posted" for record in self):
            raise UserError(_("Posted owner loan transactions cannot be edited."))
        if "state" in vals or "move_id" in vals:
            raise UserError(_("Use Post to finalize an owner loan transaction."))
        return super().write(vals)

    def unlink(self):
        if any(record.state == "posted" for record in self):
            raise UserError(_("Posted owner loan transactions cannot be deleted."))
        return super().unlink()
