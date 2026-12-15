{
    "name": "Daily Cash Flow Dashboard",
    "version": "18.0.1.1.0",
    "license": "LGPL-3",
    "category": "Accounting/Accounting",
    "depends": ["daily_cash_closing", "web"],
    "data": ["dashboard.xml"],
    "assets": {"web.assets_backend": [
        "daily_cash_dashboard/static/src/dashboard.js",
        "daily_cash_dashboard/static/src/dashboard.xml",
        "daily_cash_dashboard/static/src/dashboard.scss",
    ]},
}
