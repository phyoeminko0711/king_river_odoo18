from odoo import Command, api, fields, models, _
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
    main_cash_id = fields.Many2one("account.journal", readonly=True, copy=False, ondelete="restrict")
    opening_move_id = fields.Many2one("account.move", readonly=True, copy=False, ondelete="restrict")
    handover_move_id = fields.Many2one("account.move", readonly=True, copy=False, ondelete="restrict")
    carry_cash = fields.Monetary(readonly=True, copy=False, string="Previous Balance")
    partial_handover = fields.Boolean(string="Keep Cash Overnight", copy=False)
    return_amount = fields.Monetary(string="Owner Handover", copy=False)
    handover_amount = fields.Monetary(compute="_compute_handover")
    remaining_cash = fields.Monetary(compute="_compute_handover")

    @api.depends("main_cash_id", "actual_counted", "partial_handover", "return_amount", "handover_move_id", "state")
    def _compute_handover(self):
        for record in self:
            record.handover_amount = (record.return_amount if record.partial_handover else record.actual_counted) if record.handover_move_id else 0
            record.remaining_cash = record.actual_counted - record.handover_amount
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
            "main_cash_id", "opening_move_id", "handover_move_id", "carry_cash",
            "closed_by_id", "closed_at", "snapshot_opening", "snapshot_in",
            "snapshot_out", "snapshot_owner_funding", "snapshot_owner_repayment",
            "snapshot_expected", "snapshot_difference",
        }
        if (any(self.env.context.get("default_" + key) for key in protected)
                or any(vals.get("state", self.env.context.get("default_state", "draft")) != "draft"
                       or protected.intersection(vals) for vals in vals_list)):
            raise UserError(_("Create a draft closing, then use Close Day."))
        return super().create(vals_list)

    def _cash_transfer(self, amount, opening, reference=False):
        self.ensure_one()
        cashier = self.journal_id
        cashier._check_daily_cash_pair()
        self._check_journal()
        main = cashier.daily_main_cash_id
        if not main or (not opening and main != self.main_cash_id):
            raise UserError(_("Check the Main Cash journal configured at opening."))
        if not opening and self.opening_move_id:
            lines = self.opening_move_id.line_ids
            if (self.opening_move_id.state != "posted"
                    or lines.filtered("credit").account_id != main.default_account_id
                    or lines.filtered("debit").account_id != cashier.default_account_id):
                raise UserError(_("Check the opening entry and cash accounts before handover."))
        source, target = (main, cashier) if opening else (cashier, main)
        label = _("Morning Cash Opening") if opening else _("Cash Handover")
        move = self.env["account.move"].with_company(self.company_id).create({
            "move_type": "entry", "journal_id": source.id, "date": self.date,
            "ref": " / ".join(filter(None, [label, cashier.name, reference])),
            "line_ids": [
                Command.create(dict(account_id=target.default_account_id.id, debit=amount, name=label)),
                Command.create(dict(account_id=source.default_account_id.id, credit=amount, name=label)),
            ],
        })
        move.action_post()
        if move.date != self.date or move.state != "posted":
            raise UserError(_("Cash transfer must post on the selected date. Check lock dates."))
        return move

    @api.model
    def _previous_cash(self, journal, date):
        previous = self.search([
            ("journal_id", "=", journal.id), ("company_id", "=", journal.company_id.id),
            ("date", "<", date), ("main_cash_id", "!=", False),
        ], order="date desc", limit=1)
        if not previous:
            return 0.0
        return previous.remaining_cash if previous.state == "closed" else previous.expected_closing

    def _check_latest_session(self, remaining=None):
        following = self.search([("journal_id", "=", self.journal_id.id),
                                 ("date", ">", self.date), ("main_cash_id", "!=", False)],
                                order="date", limit=1)
        if following and (remaining is None or self.currency_id.compare_amounts(
                remaining, following.carry_cash)):
            raise UserError(_("A later cashier session already exists. Do not change its opening balance."))

    def _open_cash_day(self, amount, reference):
        self.ensure_one()
        if self.state != "draft" or self.main_cash_id:
            raise UserError(_("This day was already opened or closed."))
        self._check_latest_session()
        self._check_journal()
        self.journal_id._check_daily_cash_pair()
        carry = self._previous_cash(self.journal_id, self.date)
        amount = self.currency_id.round(amount)
        if not self.journal_id.daily_main_cash_id or amount < 0 or carry + amount <= 0:
            raise ValidationError(_("Select a configured cashier and a positive total opening."))
        move = self._cash_transfer(amount, True, reference) if amount else False
        super().write({"opening_move_id": move.id if move else False, "carry_cash": carry,
                       "main_cash_id": self.journal_id.daily_main_cash_id.id})

    def _ledger_amounts(self):
        self.ensure_one()
        line_model = self.env["account.move.line"]
        domain = [
            ("company_id", "=", self.company_id.id),
            ("parent_state", "=", "posted"),
            ("account_id", "=", self.journal_id.default_account_id.id),
        ]
        opening = [] if self.main_cash_id else line_model.read_group(
            domain + [("date", "<", self.date)], ["balance:sum"], [])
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
        initial = opening[0]["balance"] if opening else 0.0
        incoming = period[0]["debit"] if period else 0.0
        outgoing = period[0]["credit"] if period else 0.0
        if self.main_cash_id:
            def transfer_amount(move, field):
                rows = line_model.read_group(period_domain + [("move_id", "=", move.id)],
                                             [field + ":sum"], [])
                return (rows[0][field] or 0.0) if rows else 0.0
            manual = transfer_amount(self.opening_move_id, "debit") if self.opening_move_id else 0
            initial = self.carry_cash + manual
            incoming -= manual
            if self.handover_move_id:
                outgoing -= transfer_amount(self.handover_move_id, "credit")
        return {
            "opening": initial,
            "in": incoming,
            "out": outgoing,
            "owner_funding": loan_lines[0]["debit"] if loan_lines else 0.0,
            "owner_repayment": loan_lines[0]["credit"] if loan_lines else 0.0,
        }

    @api.depends("date", "journal_id", "company_id", "actual_counted", "state",
                 "snapshot_opening", "snapshot_in", "snapshot_out",
                 "snapshot_owner_funding", "snapshot_owner_repayment",
                 "snapshot_expected", "snapshot_difference", "main_cash_id", "carry_cash", "opening_move_id", "handover_move_id")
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
            if record.journal_id.daily_main_cash_id and not record.main_cash_id:
                raise UserError(_("Post Morning Cash Opening before closing this cashier journal."))
            values = record._ledger_amounts()
            expected = values["opening"] + values["in"] - values["out"]
            difference = record.actual_counted - expected
            if not record.company_id.currency_id.is_zero(difference) and not record.note:
                raise ValidationError(_("Explain the difference before closing."))
            handover = False
            if record.main_cash_id:
                if record.opening_move_id and record.opening_move_id.state != "posted":
                    raise UserError(_("Opening transfer must be posted."))
                if not values["opening"] or record.actual_counted < 0:
                    raise UserError(_("Check the posted opening and enter a non-negative cash count."))
                amount = record.return_amount if record.partial_handover else record.actual_counted
                if amount < 0 or amount > record.actual_counted:
                    raise ValidationError(_("Handover must be between zero and the counted amount."))
                record._check_latest_session(record.actual_counted - amount)
                if not record.currency_id.is_zero(amount):
                    handover = record._cash_transfer(amount, False).id
            super(DailyCashClosing, record).write({
                "handover_move_id": handover,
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
        if self.main_cash_id and {"company_id", "date", "journal_id"}.intersection(vals):
            raise UserError(_("An opened cashier session cannot be moved."))
        if any(record.state == "closed" for record in self):
            raise UserError(_("Closed daily balances cannot be edited."))
        if set(vals) & {
            "main_cash_id", "opening_move_id", "handover_move_id", "carry_cash",
            "state", "closed_by_id", "closed_at", "snapshot_opening",
            "snapshot_in", "snapshot_out", "snapshot_owner_funding",
            "snapshot_owner_repayment", "snapshot_expected", "snapshot_difference",
        }:
            raise UserError(_("Use Close Day to finalize the counted balance."))
        return super().write(vals)

    def unlink(self):
        if self.main_cash_id:
            raise UserError(_("An opened cashier session cannot be deleted."))
        if any(record.state == "closed" for record in self):
            raise UserError(_("Closed daily balances cannot be deleted."))
        return super().unlink()
