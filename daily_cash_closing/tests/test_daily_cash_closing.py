from odoo import Command
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged("post_install", "-at_install")
class TestDailyCashClosing(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.journal = cls.company_data["default_journal_bank"]
        cls.company = cls.journal.company_id
        cls.loan_account = cls.env["account.account"].create({
            "name": "Owner Loan Test",
            "code": "999901",
            "account_type": "liability_current",
            "company_ids": [Command.set(cls.company.ids)],
        })

    def _loan(self, direction, amount):
        return self.env["daily.owner.loan.transaction"].create({
            "reference": f"Owner {direction}",
            "date": "2026-01-10",
            "company_id": self.company.id,
            "journal_id": self.journal.id,
            "owner_id": self.partner_a.id,
            "loan_account_id": self.loan_account.id,
            "direction": direction,
            "amount": amount,
        })

    def _closing(self, actual):
        return self.env["daily.cash.closing"].create({
            "date": "2026-01-10",
            "company_id": self.company.id,
            "journal_id": self.journal.id,
            "actual_counted": actual,
        })

    def test_owner_loan_and_counted_closing(self):
        funding = self._loan("funding", 1000)
        funding.action_post()
        self.assertEqual(funding.move_id.state, "posted")
        closing = self._closing(1050)
        self.assertEqual(closing.owner_funding, 1000)
        self.assertEqual(closing.cash_in, 1000)
        self.assertEqual(closing.expected_closing, 1000)
        with self.assertRaises(ValidationError):
            closing.action_close()
        closing.note = "Counted 50 more"
        closing.action_close()
        self.assertEqual(closing.difference, 50)
        with self.assertRaises(UserError):
            closing.actual_counted = 1000
        repayment = self._loan("repayment", 200)
        repayment.action_post()
        closing.invalidate_recordset()
        self.assertEqual(closing.expected_closing, 1000)
        self.assertEqual(closing.late_entry_difference, -200)

    def test_manual_journal_entry_changes_closing(self):
        closing = self._closing(300)
        move = self.env["account.move"].with_company(self.company).create({
            "move_type": "entry",
            "date": closing.date,
            "journal_id": self.company_data["default_journal_misc"].id,
            "line_ids": [
                Command.create({"name": "Manual cash", "account_id": self.journal.default_account_id.id, "debit": 300}),
                Command.create({"name": "Owner liability", "account_id": self.loan_account.id, "credit": 300}),
            ],
        })
        move.action_post()
        closing.invalidate_recordset()
        self.assertEqual(closing.cash_in, 300)
        self.assertEqual(closing.expected_closing, 300)
        closing.action_close()
        self.assertEqual(closing.difference, 0)
