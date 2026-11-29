from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestProductCategoryVisibility(TransactionCase):
    def test_sales_user_hidden_category_inventory_user_visible(self):
        root = self.env["product.category"].create({"name": "Restricted Parent"})
        child = self.env["product.category"].create({
            "name": "Restricted Child", "parent_id": root.id,
        })
        hidden_product = self.env["product.template"].create({
            "name": "Restricted Service", "categ_id": child.id,
            "type": "service",
        })
        visible_product = self.env["product.template"].create({
            "name": "Visible Service", "type": "service",
        })
        sale_group = self.env.ref("sales_team.group_sale_salesman")
        stock_group = self.env.ref("stock.group_stock_user")
        pale_user = self.env["res.users"].create({
            "name": "Pale Test User",
            "login": "pale-product-visibility-test",
            "groups_id": [Command.set(sale_group.ids)],
            "hidden_product_category_ids": [Command.set(root.ids)],
        })
        saloon_user = self.env["res.users"].create({
            "name": "Saloon Test User",
            "login": "saloon-product-visibility-test",
            "groups_id": [Command.set(sale_group.ids)],
        })
        inventory_user = self.env["res.users"].create({
            "name": "Inventory Test User",
            "login": "inventory-product-visibility-test",
            "groups_id": [Command.set((sale_group | stock_group).ids)],
            "hidden_product_category_ids": [Command.set(root.ids)],
        })

        template_model = self.env["product.template"]
        variant_model = self.env["product.product"]
        category_model = self.env["product.category"]
        for model, record in (
            (template_model, hidden_product),
            (variant_model, hidden_product.product_variant_id),
            (category_model, root),
            (category_model, child),
        ):
            self.assertFalse(model.with_user(pale_user).search([("id", "=", record.id)]))
            self.assertTrue(model.with_user(saloon_user).search([("id", "=", record.id)]))
            self.assertTrue(model.with_user(inventory_user).search([("id", "=", record.id)]))
        self.assertTrue(template_model.with_user(pale_user).search([
            ("id", "=", visible_product.id),
        ]))

        partner = self.env["res.partner"].create({"name": "Visibility Test Customer"})
        order = self.env["sale.order"].create({
            "partner_id": partner.id,
            "order_line": [Command.create({
                "product_id": hidden_product.product_variant_id.id,
                "product_uom_qty": 1,
            })],
        })
        with self.assertRaises(ValidationError):
            order.with_user(pale_user)._check_warehouse_sale_stock()
