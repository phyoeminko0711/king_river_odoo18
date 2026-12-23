from datetime import date

from odoo import Command
from odoo.tests import tagged
from odoo.exceptions import UserError
from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged("post_install", "-at_install")
class TestDashboard(AccountTestInvoicingCommon):
    def test_periods(self):
        period = self.env["daily.cash.closing"]._flow_period
        self.assertEqual(period(date(2024, 2, 28), "month"),
                         (date(2024, 2, 1), date(2024, 2, 29)))
        self.assertEqual(period(date(2024, 2, 28), "week"),
                         (date(2024, 2, 26), date(2024, 3, 3)))

    def test_cashier_round_trip(self):
        company = self.company_data["default_journal_bank"].company_id
        journals = self.env["account.journal"].with_company(company)
        main, cashier = journals.create([
            {"name": "Main Cash Test", "type": "cash", "code": "TMAIN"},
            {"name": "Cashier Test", "type": "cash", "code": "TTILL"},
        ])
        cashier.daily_main_cash_id = main
        day = "2026-02-02"
        wizard = self.env["daily.cash.opening"].with_company(company).create({
            "date": day, "journal_id": cashier.id, "amount": 500,
        })
        action = wizard.action_open_day()
        closing = self.env["daily.cash.closing"].with_company(company).browse(action["res_id"])
        self.assertEqual(closing.opening_move_id.state, "posted")
        self.assertEqual((closing.opening_balance, closing.cash_in), (500, 0))
        with self.assertRaises(UserError):
            wizard.action_open_day()
        closing.write({"actual_counted": 490, "note": "Short by 10"})
        closing.action_close()
        self.assertEqual(closing.handover_move_id.state, "posted")
        self.assertEqual((closing.handover_amount, closing.remaining_cash), (490, 0))
        self.assertEqual((closing.difference, closing.late_entry_difference), (-10, 0))
        with self.assertRaises(UserError):
            closing.action_close()
        row, = closing.get_daily_flow(day, "day", cashier.id)["totals"]
        self.assertEqual((row["incoming"], row["outgoing"], row["transfer"]), (0, 0, 10))
        self.assertEqual((row["count_expected"], row["expected"]), (500, 10))

        # A shortage is not physical cash to carry forward.
        wizard.write({"date": "2026-02-03", "amount": 300})
        second = closing.browse(wizard.action_open_day()["res_id"])
        self.assertEqual(second.opening_balance, 300)
        second.write({"partial_handover": True, "return_amount": 100, "actual_counted": 300})
        second.action_close()
        self.assertEqual((second.handover_amount, second.remaining_cash), (100, 200))
        wizard.write({"date": "2026-02-04", "amount": 0})
        third = closing.browse(wizard.action_open_day()["res_id"])
        self.assertFalse(third.opening_move_id)
        self.assertEqual(third.opening_balance, 200)
        wizard.write({"date": "2026-02-05", "amount": 50})
        fourth = closing.browse(wizard.action_open_day()["res_id"])
        self.assertEqual(fourth.opening_balance, 250)
        third.write({"actual_counted": 200, "partial_handover": True})
        third.action_close()
        row, = fourth.get_daily_flow("2026-02-05", "day", cashier.id)["totals"]
        self.assertEqual((row["incoming"], row["morning"], row["count_expected"]), (0, 250, 250))

    def test_closed_and_live_balances(self):
        bank = self.company_data["default_journal_bank"]
        company = bank.company_id
        closing = self.env["daily.cash.closing"].with_company(company)
        liability = self.env["account.account"].with_company(company).create({
            "name": "Dashboard Loan", "code": "998871", "account_type": "liability_current",
        })

        def loan(day, direction, amount):
            self.env["daily.owner.loan.transaction"].with_company(company).create({
                "reference": "Dashboard Test", "owner_id": self.partner_a.id,
                "loan_account_id": liability.id, "direction": direction, "date": day,
                "line_ids": [Command.create({"journal_id": bank.id, "amount": amount})],
            }).action_post()

        day = "2026-02-01"
        loan("2026-01-31", "funding", 100)
        loan(day, "funding", 40)
        record = closing.create({"journal_id": bank.id, "date": day, "actual_counted": 140})
        record.action_close()
        loan(day, "repayment", 10)
        record.invalidate_recordset()
        data = closing.get_daily_flow(day, "day", bank.id)
        row, = data["totals"]
        self.assertEqual((row["opening"], row["expected"], row["snapshot"], row["late"]),
                         (100, 130, 140, -10))
        self.assertEqual(data["trend"][day], [40, 10])
        self.assertEqual(data["breakdown"]["outgoing"]["Owner Repayment"], 10)
        self.assertEqual(data["breakdown"]["incoming"]["Owner Funding"], 40)
        self.assertEqual(len(data["rows"]), 2)
