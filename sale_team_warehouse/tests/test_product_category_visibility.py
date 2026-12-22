from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestProductCategoryVisibility(TransactionCase):
    def test_hidden_category_applies_even_with_inventory_access(self):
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
            "groups_id": [Command.set((sale_group | stock_group).ids)],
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
            "groups_id": [Command.set(stock_group.ids)],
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
        plan = self.env["account.analytic.plan"].create({"name": "Branches"})
        account = self.env["account.analytic.account"].create({"name": "Pale", "plan_id": plan.id})
        team = self.env["crm.team"].create({
            "name": "Pale", "member_ids": [Command.link(pale_user.id)],
            "warehouse_id": self.env["stock.warehouse"].search(
                [("company_id", "=", self.env.company.id)], limit=1).id,
        })
        sales = self.env["sale.order"].with_user(pale_user)
        with self.assertRaises(ValidationError):
            sales.create({"partner_id": partner.id})
        team.analytic_account_id = account
        defaults = sales.default_get(["team_id", "warehouse_id", "analytic_account_id"])
        self.assertEqual(defaults["team_id"], team.id)
        self.assertEqual(defaults["analytic_account_id"], account.id)
        self.assertEqual(defaults["warehouse_id"], team.warehouse_id.id)
        restricted, allowed = variant_model.create([
            {"name": "Restricted Part", "categ_id": child.id, "is_storable": True},
            {"name": "Visible Part", "is_storable": True},
        ])
        for part in (restricted, allowed):
            self.env["stock.quant"]._update_available_quantity(
                part, team.warehouse_id.lot_stock_id, 1,
            )
        draft = sales.new({"team_id": team.id, "warehouse_id": team.warehouse_id.id})
        self.assertIn(restricted.id, draft.sudo().available_sale_product_ids.ids)
        self.assertNotIn(restricted.id, draft.available_sale_product_ids.ids)
        self.assertNotIn(restricted.product_tmpl_id.id, draft.available_sale_template_ids.ids)
        self.assertIn(allowed.id, draft.available_sale_product_ids.ids)
        self.assertIn(allowed.product_tmpl_id.id, draft.available_sale_template_ids.ids)

        order = self.env["sale.order"].create({
            "team_id": team.id,
            "partner_id": partner.id,
            "order_line": [Command.create({
                "product_id": hidden_product.product_variant_id.id,
                "product_uom_qty": 1,
            })],
        })
        with self.assertRaises(ValidationError):
            order.with_user(pale_user)._check_warehouse_sale_stock()
        self.assertEqual(order.order_line.analytic_distribution, {str(account.id): 100.0})
