from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError


class DailyCashClosing(models.Model):
    _name = "daily.cash.closing"
    _description = "Daily Cash and Bank Closing"
    _order = "date desc, journal_id"
    _rec_name = "journal_id"

    date = fields.Date(required=True, default=fields.Date.context_today)
    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related="company_id.currency_id")
    journal_id = fields.Many2one("account.journal", required=True, domain="[('type', 'in', ('cash', 'bank')), ('company_id', '=', company_id)]")
    journal_type = fields.Selection(related="journal_id.type")
    state = fields.Selection([("draft", "Draft"), ("closed", "Closed")], default="draft", required=True)
    actual_counted = fields.Monetary(string="Actual Cash Count / Bank Balance", currency_field="currency_id", required=True)
    note = fields.Text(string="Difference Explanation")
    opening_balance = fields.Monetary(compute="_compute_amounts", currency_field="currency_id")
    cash_in = fields.Monetary(compute="_compute_amounts", currency_field="currency_id")
    cash_out = fields.Monetary(compute="_compute_amounts", currency_field="currency_id")
    owner_funding = fields.Monetary(compute="_compute_amounts", currency_field="currency_id")
    owner_repayment = fields.Monetary(compute="_compute_amounts", currency_field="currency_id")
    expected_closing = fields.Monetary(compute="_compute_amounts", currency_field="currency_id")
    difference = fields.Monetary(compute="_compute_amounts", currency_field="currency_id")
    late_entry_difference = fields.Monetary(compute="_compute_amounts", currency_field="currency_id")
    closed_by_id = fields.Many2one("res.users", readonly=True, copy=False)
    closed_at = fields.Datetime(readonly=True, copy=False)
    snapshot_opening = fields.Monetary(readonly=True, currency_field="currency_id", copy=False)
    snapshot_in = fields.Monetary(readonly=True, currency_field="currency_id", copy=False)
    snapshot_out = fields.Monetary(readonly=True, currency_field="currency_id", copy=False)
    snapshot_owner_funding = fields.Monetary(readonly=True, currency_field="currency_id", copy=False)
    snapshot_owner_repayment = fields.Monetary(readonly=True, currency_field="currency_id", copy=False)
    snapshot_expected = fields.Monetary(readonly=True, currency_field="currency_id", copy=False)
    snapshot_difference = fields.Monetary(readonly=True, currency_field="currency_id", copy=False)

    _sql_constraints = [
        ("unique_journal_date", "unique(company_id, journal_id, date)", "A closing already exists for this journal and date."),
    ]

    @api.constrains("journal_id", "company_id")
    def _check_journal(self):
        for record in self:
            if record.journal_id.company_id != record.company_id or record.journal_id.type not in ("bank", "cash"):
                raise ValidationError(_("Choose a cash or bank journal in the closing company."))
            if record.journal_id.currency_id and record.journal_id.currency_id != record.company_id.currency_id:
                raise ValidationError(_("This report currently supports company-currency journals only."))
            if record.journal_id.default_account_id.account_type != "asset_cash":
                raise ValidationError(_("Configure a cash/bank account on the selected journal."))
            shared = self.env["account.journal"].search_count([
                ("company_id", "=", record.company_id.id),
                ("type", "in", ("cash", "bank")),
                ("default_account_id", "=", record.journal_id.default_account_id.id),
                ("id", "!=", record.journal_id.id),
            ])
            if shared:
                raise ValidationError(_("Each cash/bank journal needs its own liquidity account for daily closing."))

    @api.model_create_multi
    def create(self, vals_list):
        protected = {
            "closed_by_id", "closed_at", "snapshot_opening", "snapshot_in",
            "snapshot_out", "snapshot_owner_funding", "snapshot_owner_repayment",
            "snapshot_expected", "snapshot_difference",
        }
        if any(vals.get("state", "draft") != "draft" or protected.intersection(vals) for vals in vals_list):
            raise UserError(_("Create a draft closing, then use Close Day."))
        return super().create(vals_list)

    def _ledger_amounts(self):
        self.ensure_one()
        line_model = self.env["account.move.line"]
        domain = [
            ("company_id", "=", self.company_id.id),
            ("parent_state", "=", "posted"),
            ("account_id", "=", self.journal_id.default_account_id.id),
        ]
        opening = line_model.read_group(domain + [("date", "<", self.date)], ["balance:sum"], [])
        period = line_model.read_group(domain + [("date", "=", self.date)], ["debit:sum", "credit:sum"], [])
        period_domain = domain + [("date", "=", self.date)]
        loan_moves = self.env["daily.owner.loan.line"].search([
            ("company_id", "=", self.company_id.id),
            ("journal_id", "=", self.journal_id.id),
            ("loan_id.date", "=", self.date),
            ("loan_id.state", "=", "posted"),
        ]).mapped("move_id")
        loan_lines = line_model.read_group(
            period_domain + [("move_id", "in", loan_moves.ids)],
            ["debit:sum", "credit:sum"], [],
        ) if loan_moves else []
        return {
            "opening": opening[0]["balance"] if opening else 0.0,
            "in": period[0]["debit"] if period else 0.0,
            "out": period[0]["credit"] if period else 0.0,
            "owner_funding": loan_lines[0]["debit"] if loan_lines else 0.0,
            "owner_repayment": loan_lines[0]["credit"] if loan_lines else 0.0,
        }

    @api.depends("date", "journal_id", "company_id", "actual_counted", "state",
                 "snapshot_opening", "snapshot_in", "snapshot_out",
                 "snapshot_owner_funding", "snapshot_owner_repayment",
                 "snapshot_expected", "snapshot_difference")
    def _compute_amounts(self):
        for record in self:
            if not record.date or not record.journal_id:
                values = {"opening": 0.0, "in": 0.0, "out": 0.0, "owner_funding": 0.0, "owner_repayment": 0.0}
            else:
                values = record._ledger_amounts()
            live_expected = values["opening"] + values["in"] - values["out"]
            if record.state == "closed":
                record.opening_balance = record.snapshot_opening
                record.cash_in = record.snapshot_in
                record.cash_out = record.snapshot_out
                record.owner_funding = record.snapshot_owner_funding
                record.owner_repayment = record.snapshot_owner_repayment
                record.expected_closing = record.snapshot_expected
                record.difference = record.snapshot_difference
                record.late_entry_difference = live_expected - record.snapshot_expected
            else:
                record.opening_balance = values["opening"]
                record.cash_in = values["in"]
                record.cash_out = values["out"]
                record.owner_funding = values["owner_funding"]
                record.owner_repayment = values["owner_repayment"]
                record.expected_closing = live_expected
                record.difference = record.actual_counted - live_expected
                record.late_entry_difference = 0.0

    def action_close(self):
        if not self.env.user.has_group("account.group_account_user"):
            raise AccessError(_("Accounting access is required to close a day."))
        for record in self:
            if record.state != "draft":
                raise UserError(_("This day is already closed."))
            values = record._ledger_amounts()
            expected = values["opening"] + values["in"] - values["out"]
            difference = record.actual_counted - expected
            if not record.company_id.currency_id.is_zero(difference) and not record.note:
                raise ValidationError(_("Explain the difference before closing."))
            super(DailyCashClosing, record).write({
                "snapshot_opening": values["opening"],
                "snapshot_in": values["in"],
                "snapshot_out": values["out"],
                "snapshot_owner_funding": values["owner_funding"],
                "snapshot_owner_repayment": values["owner_repayment"],
                "snapshot_expected": expected,
                "snapshot_difference": difference,
                "closed_by_id": self.env.user.id,
                "closed_at": fields.Datetime.now(),
                "state": "closed",
            })

    def action_view_journal_items(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Cash/Bank Journal Items"),
            "res_model": "account.move.line",
            "view_mode": "list,form",
            "domain": [
                ("company_id", "=", self.company_id.id),
                ("parent_state", "=", "posted"),
                ("account_id", "=", self.journal_id.default_account_id.id),
                ("date", "=", self.date),
            ],
        }

    def write(self, vals):
        if any(record.state == "closed" for record in self):
            raise UserError(_("Closed daily balances cannot be edited."))
        if set(vals) & {
            "state", "closed_by_id", "closed_at", "snapshot_opening",
            "snapshot_in", "snapshot_out", "snapshot_owner_funding",
            "snapshot_owner_repayment", "snapshot_expected", "snapshot_difference",
        }:
            raise UserError(_("Use Close Day to finalize the counted balance."))
        return super().write(vals)

    def unlink(self):
        if any(record.state == "closed" for record in self):
            raise UserError(_("Closed daily balances cannot be deleted."))
        return super().unlink()
