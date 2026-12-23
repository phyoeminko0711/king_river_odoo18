from collections import Counter, defaultdict
from datetime import timedelta

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError


CATEGORIES = {
    "parts": "Spare Parts", "service": "Service", "expense": "Expense",
    "customer": "Customer Advance", "supplier": "Supplier Advance",
    "employee": "Employee Advance", "transfer": "Internal Transfer",
    "discount": "Write-off Discount", "other": "Other",
}


class Account(models.Model):
    _inherit = "account.account"

    daily_flow_category = fields.Selection(
        list(CATEGORIES.items()), string="Daily Cash Flow Category",
        help="Use for dedicated counterpart accounts. Map write-offs only on dedicated discount accounts.",
    )


class DailyClosing(models.Model):
    _inherit = "daily.cash.closing"

    @api.model
    def _flow_period(self, date, period):
        if period == "week":
            start = date - timedelta(days=date.weekday())
            return start, start + timedelta(days=6)
        if period == "month":
            return date.replace(day=1), date + relativedelta(day=31)
        if period != "day":
            raise UserError(_("Invalid reporting period."))
        return date, date

    @api.model
    def _flow_category(self, move, incoming, owners):
        if move.id in owners:
            return "Owner Funding" if incoming else "Owner Repayment"
        counterparts = move.line_ids.filtered(lambda l: l.account_id.account_type != "asset_cash")
        if len(move.line_ids.account_id.filtered(lambda a: a.account_type == "asset_cash")) > 1:
            return "Internal Transfer"
        codes = set(counterparts.account_id.mapped("daily_flow_category")) - {False, "discount"}
        if len(codes) == 1:
            return CATEGORIES[codes.pop()]
        if codes:
            return "Mixed"
        payment = move.origin_payment_id
        if payment:
            if payment.partner_type == "supplier":
                return "Supplier Refund" if incoming else "Supplier Payment"
            if not incoming:
                return "Customer Refund"
            invoices = payment.reconciled_invoice_ids
            codes = set(invoices.invoice_line_ids.account_id.mapped("daily_flow_category"))
            if invoices and len(codes) == 1 and codes <= {"parts", "service"}:
                return CATEGORIES[codes.pop()]
            return "Customer Receipt"
        types = set(counterparts.account_id.mapped("account_type"))
        if types and all(t.startswith("expense") for t in types):
            return "Expense"
        return "Other"

    @api.model
    def _receipt_category(self, line):
        if (getattr(line, "repair_charge_line_id", False)
                or line.product_id.type == "service"
                or line.account_id.daily_flow_category == "service"):
            return "Service Income"
        if not line.product_id:
            return "Other Receipts"
        category = line.product_id.categ_id
        while category.parent_id and category.parent_id != self.env.ref("product.product_category_all", False):
            category = category.parent_id
        return category.name or "Spare Parts"

    @api.model
    def _matched_sources(self, line):
        # Work in company currency, using the actual partial matches, not invoice residuals.
        for match in line.matched_debit_ids | line.matched_credit_ids:
            other = match.credit_move_id if match.debit_move_id == line else match.debit_move_id
            yield other.move_id, match.amount

    @api.model
    def _flow_parts(self, move, incoming, fallback, analytic, depth=0):
        counterpart = move.line_ids.filtered(lambda l: l.account_id.account_type != "asset_cash"
                                             and (l.balance < 0 if incoming else l.balance > 0))
        basis = sum(abs(l.balance) for l in counterpart)
        if not basis:
            return {} if analytic and analytic != -1 else {fallback: 1}
        weights = defaultdict(float)

        def add(label, line, weight):
            if analytic == -1:
                if line.analytic_distribution:
                    return
            elif analytic:
                share = sum(pct for key, pct in (line.analytic_distribution or {}).items()
                            if str(analytic) in key.split(","))
                weight *= share / 100
            if weight:
                weights[label] += weight

        for line in counterpart:
            left = abs(line.balance)
            for source, matched in self._matched_sources(line):
                if not left:
                    break
                amount = min(left, matched)
                if source.is_invoice(include_receipts=True):
                    items = source.invoice_line_ids.filtered(lambda l: l.display_type == "product")
                    total = sum(l.price_total for l in items)
                    if not total:
                        continue
                    for item in items:
                        label = self._receipt_category(item) if incoming and source.move_type in (
                            "out_invoice", "out_receipt") else fallback
                        if not incoming and source.move_type in ("in_invoice", "in_receipt"):
                            label = "Supplier Payment"
                        add(label, item, amount / basis * item.price_total / total)
                elif source.origin_payment_id and depth == 0:
                    # Bank statement clearing a payment through an outstanding account.
                    category = self._flow_category(source, incoming, set())
                    for label, ratio in self._flow_parts(source, incoming, category, analytic, 1).items():
                        weights[label] += amount / basis * ratio
                else:
                    continue
                left -= amount
            if left:
                label = fallback
                if line.account_id.account_type == "liability_payable" and not incoming and fallback == "Other":
                    label = "Supplier Payment"
                add(label, line, left / basis)
        return weights

    @api.model
    def get_daily_flow(self, date=False, period="day", journal_id=False, analytic_id=False):
        if not self.env.user.has_group("account.group_account_user"):
            raise AccessError(_("Accounting access required."))
        company = self.env.company
        analytics = self.env["account.analytic.account"].search([("company_id", "in", [False, company.id])])
        if analytic_id and analytic_id != -1 and analytic_id not in analytics.ids:
            raise UserError(_("Select an available analytic account."))
        date = fields.Date.to_date(date) or fields.Date.context_today(self)
        start, end = self._flow_period(date, period)
        journals = self.env["account.journal"].search([
            ("company_id", "=", company.id), ("type", "in", ["cash", "bank"]),
        ])
        counts = Counter(j.default_account_id.id for j in journals)
        valid = journals.filtered(lambda j: j.default_account_id.account_type == "asset_cash"
            and counts[j.default_account_id.id] == 1
            and (not j.currency_id or j.currency_id == company.currency_id))
        selected = valid.filtered(lambda j: not journal_id or j.id == journal_id)
        if journal_id and not selected:
            raise UserError(_("Choose an eligible cash or bank journal."))
        accounts = {j.default_account_id.id: j for j in selected}
        domain = [("company_id", "=", company.id), ("parent_state", "=", "posted"),
                  ("account_id", "in", list(accounts))]
        aml = self.env["account.move.line"]
        opening = dict(aml._read_group(domain + [("date", "<", start)],
                                       ["account_id"], ["balance:sum"]))
        totals = {j.id: dict(id=j.id, name=j.name, type=j.type,
                             opening=opening.get(j.default_account_id, 0), incoming=0, outgoing=0,
                             transfer=0, cashier=bool(j.daily_main_cash_id))
                  for j in selected}
        trend_start = start - timedelta(days=6) if period == "day" else start
        sessions = self.search([("company_id", "=", company.id), ("date", ">=", trend_start),
                                ("date", "<=", end), ("main_cash_id", "!=", False)])
        transfers = {m.id: "Morning Cash Opening" for m in sessions.opening_move_id}
        transfers.update({m.id: "Cash Handover" for m in sessions.handover_move_id})
        trend = {str(trend_start + timedelta(days=i)): [0, 0]
                 for i in range((end - trend_start).days + 1)}
        lines = aml.search(domain + [("date", ">=", trend_start), ("date", "<=", end)],
                           order="date desc, id desc")
        owners = set(self.env["daily.owner.loan.line"].search([
            ("company_id", "=", company.id), ("journal_id", "in", selected.ids),
            ("loan_id.state", "=", "posted"), ("loan_id.date", ">=", trend_start),
            ("loan_id.date", "<=", end),
        ]).move_id.ids)
        rows = []
        breakdown = {"incoming": defaultdict(float), "outgoing": defaultdict(float)}
        for line in lines:
            journal = accounts[line.account_id.id]
            move = line.move_id
            for direction, amount in (("incoming", line.debit), ("outgoing", line.credit)):
                if not amount:
                    continue
                category = transfers.get(move.id) or self._flow_category(move, direction == "incoming", owners)
                internal = (move.id in transfers or category == "Internal Transfer"
                            or move.origin_payment_id.paired_internal_transfer_payment_id
                            or (company.transfer_account_id and company.transfer_account_id in move.line_ids.account_id))
                if internal:
                    if analytic_id or line.date < start:
                        continue
                    if move.id not in transfers:
                        category = "Internal Transfer"
                    totals[journal.id]["transfer"] += amount if direction == "incoming" else -amount
                    parts = {category: 1}
                else:
                    parts = self._flow_parts(move, direction == "incoming", category, analytic_id)
                # Cumulative rounding ensures a split receipt still totals the posted amount.
                weight = allocated = 0
                for index, (label, share) in enumerate(parts.items()):
                    weight += share
                    portion = company.currency_id.round(amount * weight) - allocated
                    allocated += portion
                    if company.currency_id.is_zero(portion):
                        continue
                    if not internal:
                        trend[str(line.date)][direction == "outgoing"] += portion
                    if line.date < start:
                        continue
                    if not internal:
                        totals[journal.id][direction] += portion
                        breakdown[direction][label] += portion
                    rows.append(dict(id=f"{line.id}:{index}", move=move.id, ref=move.name, date=str(line.date),
                                     label=line.name or move.ref or "", journal=journal.name,
                                     category=label, incoming=direction == "incoming", amount=portion))
        closings = self.search([("company_id", "=", company.id), ("date", "=", date),
                                ("journal_id", "in", selected.ids)]) if period == "day" and not analytic_id else self.browse()
        for c in closings:
            totals[c.journal_id.id].update(closing=c.id, state=c.state, actual=c.actual_counted,
                                           snapshot=c.expected_closing, late=c.late_entry_difference)
            if c.main_cash_id:
                totals[c.journal_id.id].update(session=True, morning=c.opening_balance, live=c.expected_closing + c.late_entry_difference,
                                               handover=c.handover_amount, remaining=c.remaining_cash)
        for item in totals.values():
            net = item["incoming"] - item["outgoing"]
            item["expected"] = item["opening"] + net + item["transfer"]
            item["count_expected"] = item["live"] if item.get("session") else item["expected"]
        # Discounts are informational, once per linked document, never extra cash flows.
        moves = self.env["account.move"] if analytic_id else lines.filtered(lambda l: l.date >= start).move_id
        invoices = moves.origin_payment_id.reconciled_invoice_ids.filtered(
            lambda m: m.move_type == "out_invoice" and m.state == "posted"
            and m.currency_id == company.currency_id)
        discounts = sum(l.price_unit * l.quantity * l.discount / 100
                        for l in invoices.invoice_line_ids if l.display_type == "product")
        writeoffs = sum(l.balance for l in moves.line_ids
                        if l.account_id.daily_flow_category == "discount")
        shifts = []
        if analytic_id:
            sessions = self.browse()
            for row in totals.values():
                for key in ("expected", "count_expected", "opening", "transfer"):
                    row[key] = None
        for c in sessions.sorted(lambda rec: (rec.date, rec.id)):
            if c.date < start or c.journal_id not in selected:
                continue
            closed = c.state == "closed"
            shifts.append(dict(
                id=c.id, date=str(c.date), name=c.journal_id.name, closed=closed,
                opening=c.snapshot_opening if closed else c.opening_balance,
                expected=c.snapshot_expected if closed else c.expected_closing,
                actual=c.actual_counted, handover=c.handover_amount,
            ))
        return dict(date=str(date), start=str(start), end=str(end), currency=company.currency_id.name,
                    analytics=[dict(id=-1, name=_("Unassigned"))] + [dict(id=a.id, name=a.display_name) for a in analytics],
                    shifts=shifts,
                    digits=company.currency_id.decimal_places, company=company.name,
                    journals=[dict(id=j.id, name=j.name) for j in valid],
                    excluded=(journals - valid).mapped("name"), totals=list(totals.values()),
                    breakdown=breakdown, rows=rows, trend=trend, discounts=discounts, writeoffs=writeoffs)
