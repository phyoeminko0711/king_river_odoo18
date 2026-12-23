from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class AccountJournal(models.Model):
    _inherit = "account.journal"

    daily_main_cash_id = fields.Many2one(
        "account.journal", string="Main Cash Journal", ondelete="restrict",
        check_company=True, copy=False,
        help="Set only on a cashier cash journal. Close Day posts the handover to this journal.",
    )

    @api.constrains("daily_main_cash_id", "default_account_id", "type", "currency_id", "company_id")
    def _check_daily_cash_pair(self):
        for journal in self:
            main = journal.daily_main_cash_id
            if not main:
                continue
            if main == journal or main.daily_main_cash_id or self.sudo().search_count([
                ("daily_main_cash_id", "=", journal.id)
            ]):
                raise ValidationError(_("A cashier journal cannot also be Main Cash."))
            if main.default_account_id == journal.default_account_id:
                raise ValidationError(_("Main Cash and Cashier Cash need distinct accounts."))
            for cash in (journal, main):
                if (not cash.active or cash.type != "cash" or cash.company_id != journal.company_id
                        or cash.default_account_id.account_type != "asset_cash"
                        or (cash.currency_id and cash.currency_id != journal.company_id.currency_id)):
                    raise ValidationError(_("Use two active cash journals in the same company and company currency."))


class MorningCashOpening(models.TransientModel):
    _name = "daily.cash.opening"
    _description = "Morning Cash Opening"

    date = fields.Date(required=True, default=fields.Date.context_today)
    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related="company_id.currency_id")
    journal_id = fields.Many2one("account.journal", string="Cashier Cash", required=True)
    main_id = fields.Many2one(related="journal_id.daily_main_cash_id", string="Main Cash")
    amount = fields.Monetary(required=True, string="Opening Cash")
    reference = fields.Char()

    previous_balance = fields.Monetary(compute="_compute_opening")
    total_opening = fields.Monetary(compute="_compute_opening")

    @api.depends("journal_id", "date", "amount")
    def _compute_opening(self):
        for wizard in self:
            wizard.previous_balance = self.env["daily.cash.closing"]._previous_cash(
                wizard.journal_id, wizard.date) if wizard.journal_id and wizard.date else 0
            wizard.total_opening = wizard.previous_balance + wizard.amount

    def action_open_day(self):
        self.ensure_one()
        if not self.env.user.has_group("account.group_account_user"):
            raise AccessError(_("Accounting access required."))
        if not self.main_id or self.company_id != self.env.company or self.journal_id.company_id != self.company_id:
            raise ValidationError(_("Select a configured cashier journal in the current company."))
        if self.currency_id.compare_amounts(self.amount, 0) < 0:
            raise ValidationError(_("Manual opening cannot be negative."))
        model = self.env["daily.cash.closing"]
        closing = model.search([("company_id", "=", self.company_id.id),
                                ("journal_id", "=", self.journal_id.id), ("date", "=", self.date)])
        if not closing:
            closing = model.create(dict(company_id=self.company_id.id, date=self.date,
                                        journal_id=self.journal_id.id, actual_counted=0))
        closing._open_cash_day(self.amount, self.reference)
        return {"type": "ir.actions.act_window", "res_model": model._name,
                "res_id": closing.id, "views": [(False, "form")], "target": "current"}
