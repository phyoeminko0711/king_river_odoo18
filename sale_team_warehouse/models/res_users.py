from odoo import fields, models


class ResUsers(models.Model):
    _inherit = "res.users"

    hidden_product_category_ids = fields.Many2many(
        "product.category",
        "sale_team_warehouse_user_hidden_category_rel",
        "user_id",
        "category_id",
        string="Hidden Product Categories",
        help="Hide these categories and their subcategories from this user's product lists. Inventory users remain unrestricted.",
    )
