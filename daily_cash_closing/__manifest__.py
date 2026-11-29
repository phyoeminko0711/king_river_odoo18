{
    "name": "Daily Cash and Bank Closing",
    "version": "18.0.1.0.0",
    "category": "Accounting/Accounting",
    "summary": "Track owner loans and reconcile daily cash and bank balances",
    "license": "LGPL-3",
    "depends": ["account"],
    "data": [
        "security/ir.model.access.csv",
        "security/record_rules.xml",
        "views/daily_cash_closing_views.xml",
        "report/daily_cash_closing_report.xml",
    ],
    "installable": True,
    "application": False,
}
