from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import float_compare


class SaleOrder(models.Model):
    _inherit = "sale.order"

    invoice_payment_status = fields.Selection(
        [
            ("not_invoiced", "Not Invoiced"),
            ("cancelled", "Cancelled"),
            ("unpaid", "Unpaid"),
            ("partial", "Partially Paid"),
            ("paid", "Paid"),
        ],
        string="Invoice Payment Status",
        compute="_compute_invoice_payment_status",
        store=True,
        groups="base.group_user",
        help="Draft and in-payment invoices count as unpaid until settled. "
             "Cancelled and fully reversed invoices are excluded from active invoices.",
    )

    @api.depends(
        "order_line.invoice_lines.move_id.move_type",
        "order_line.invoice_lines.move_id.state",
        "order_line.invoice_lines.move_id.payment_state",
    )
    def _compute_invoice_payment_status(self):
        for order in self:
            invoices = order.order_line.invoice_lines.move_id.filtered(
                lambda move: move.move_type == "out_invoice"
            )
            active = invoices.filtered(
                lambda move: move.state != "cancel" and move.payment_state != "reversed"
            )
            states = {
                move.payment_state if move.state == "posted" else "not_paid"
                for move in active
            }
            if not invoices:
                status = "not_invoiced"
            elif not states:
                status = "cancelled"
            elif states == {"paid"}:
                status = "paid"
            elif states.intersection({"paid", "partial"}):
                status = "partial"
            else:
                status = "unpaid"
            order.invoice_payment_status = status

    available_sale_product_ids = fields.Many2many(
        "product.product",
        compute="_compute_available_sale_products",
    )
    available_sale_template_ids = fields.Many2many(
        "product.template",
        compute="_compute_available_sale_products",
    )

    stock_requester_id = fields.Many2one(
        "hr.employee",
        string="Stock Requester",
        tracking=True,
        check_company=True,
    )
    stock_issuer_id = fields.Many2one(
        "hr.employee",
        string="Stock Issuer",
        tracking=True,
        check_company=True,
    )
    analytic_account_id = fields.Many2one(
        "account.analytic.account",
        string="Analytic Account",
        check_company=True,
        tracking=True,
    )

    def _get_available_sale_products(self):
        self.ensure_one()
        if not self.warehouse_id:
            return self.env["product.product"]
        products = self.env["product.product"].with_company(self.company_id).sudo()
        quant_domain = products.with_context(
            warehouse_id=self.warehouse_id.id
        )._get_domain_locations()[0]
        quantities = self.env["stock.quant"].sudo()._read_group(
            quant_domain, ["product_id"], ["available_quantity:sum"]
        )
        product_ids = [
            product.id
            for product, quantity in quantities
            if product.is_storable
            and float_compare(quantity, 0.0, precision_rounding=product.uom_id.rounding) > 0
        ]
        # Stock aggregation is elevated, but the order must only expose readable variants.
        return self.env["product.product"].search([("id", "in", product_ids)])

    @api.depends_context("uid")
    @api.depends("warehouse_id")
    def _compute_available_sale_products(self):
        for order in self:
            products = order._get_available_sale_products()
            order.available_sale_product_ids = products
            order.available_sale_template_ids = products.product_tmpl_id

    def _check_warehouse_sale_stock(self):
        for order in self.filtered(lambda order: order.state in ("draft", "sent")):
            hidden_categories = self.env.user.hidden_product_category_ids
            if hidden_categories:
                selected_products = order.order_line.mapped("product_id")
                hidden_products = self.env["product.product"].sudo().search([
                    ("id", "in", selected_products.ids),
                    ("categ_id", "child_of", hidden_categories.ids),
                ])
                if hidden_products:
                    raise ValidationError(_("A selected product belongs to a category hidden from your account."))
            quantities = {}
            for line in order.order_line:
                product = line.product_id
                if line.display_type or line.is_downpayment or not product.is_storable:
                    continue
                quantity = line.product_uom._compute_quantity(
                    line.product_uom_qty, product.uom_id, round=False
                )
                quantities[product] = quantities.get(product, 0.0) + quantity
            if not quantities:
                continue
            if not order.warehouse_id:
                raise ValidationError(_("Select a warehouse before adding stocked products."))
            products = self.env["product.product"].sudo().with_company(
                order.company_id
            ).with_context(warehouse_id=order.warehouse_id.id)
            for product, requested in quantities.items():
                available = products.browse(product.id).free_qty
                rounding = product.uom_id.rounding
                if float_compare(available, 0.0, precision_rounding=rounding) <= 0:
                    raise ValidationError(
                        _("%(product)s has no available stock in %(warehouse)s.",
                          product=product.display_name, warehouse=order.warehouse_id.name)
                    )
                if float_compare(requested, available, precision_rounding=rounding) > 0:
                    raise ValidationError(
                        _("%(product)s: requested %(requested)g exceeds %(available)g available in %(warehouse)s.",
                          product=product.display_name, requested=requested,
                          available=available, warehouse=order.warehouse_id.name)
                    )

    @api.constrains("warehouse_id", "team_id", "order_line")
    def _check_warehouse_sale_stock_constraint(self):
        self._check_warehouse_sale_stock()

    def action_confirm(self):
        self._check_warehouse_sale_stock()
        return super().action_confirm()

    def _get_product_catalog_domain(self):
        domain = super()._get_product_catalog_domain()
        self.ensure_one()
        return domain + [
            "|", ("is_storable", "=", False),
            ("id", "in", self._get_available_sale_products().ids),
        ]

    @api.constrains("pricelist_id")
    def _check_line_pricelist_currencies(self):
        for order in self:
            if any(
                line.pricelist_override_id
                and line.pricelist_override_id.currency_id != order.currency_id
                for line in order.order_line
            ):
                raise ValidationError(
                    _("Line pricelists must use the same currency as the sale order.")
                )

    def _get_header_analytic_distribution(self):
        self.ensure_one()
        if not self.analytic_account_id:
            return False
        return {str(self.analytic_account_id.id): 100.0}

    def _apply_header_analytic_distribution(self):
        for order in self:
            distribution = order._get_header_analytic_distribution()
            order.order_line.filtered(lambda line: not line.display_type).analytic_distribution = distribution

    @api.onchange("analytic_account_id")
    def _onchange_analytic_account_id(self):
        self._apply_header_analytic_distribution()

    can_choose_sale_team = fields.Boolean(compute="_compute_can_choose_sale_team")

    @api.model
    def _can_choose_team(self):
        return self.env.su or self.env.user.has_group("sales_team.group_sale_manager")

    @api.depends_context("uid")
    def _compute_can_choose_sale_team(self):
        self.can_choose_sale_team = self._can_choose_team()

    @api.model
    def _login_team(self):
        teams = self.env["crm.team"].search([
            ("company_id", "in", [False, self.env.company.id]),
            ("member_ids", "in", [self.env.uid]),
        ], limit=2)
        if len(teams) != 1:
            raise ValidationError(_("Assign your user to exactly one Sales Team."))
        return teams

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        if "team_id" in fields_list and not self._can_choose_team():
            team = self._login_team()
            vals["team_id"] = team.id
            for key in ("warehouse_id", "analytic_account_id"):
                if key in fields_list:
                    vals[key] = team[key].id
        return vals

    @api.depends("partner_id", "user_id")
    def _compute_team_id(self):
        # Keep the chosen team when a customer supplies a different salesperson.
        missing = self.filtered(lambda order: not order.team_id)
        if missing:
            super(SaleOrder, missing)._compute_team_id()

    @api.depends("user_id", "company_id", "team_id")
    def _compute_warehouse_id(self):
        super()._compute_warehouse_id()
        for order in self:
            if order.state in ("draft", "sent") and order.team_id.warehouse_id:
                order.warehouse_id = order.team_id.warehouse_id

    @api.onchange("team_id")
    def _onchange_team_id_set_warehouse(self):
        self.analytic_account_id = self.team_id.analytic_account_id
        self.warehouse_id = self.team_id.warehouse_id
        self._apply_header_analytic_distribution()

    @api.model
    def _team_values(self, team):
        if not self._can_choose_team() and team != self._login_team():
            raise AccessError(_("You can only use your assigned Sales Team."))
        if not team or not team.analytic_account_id.active:
            raise ValidationError(_("Please configure an active Analytic Account on your Sales Team before saving a Sales Order."))
        if not team.warehouse_id.active:
            raise ValidationError(_("Please configure a Warehouse on your Sales Team."))
        return dict(team_id=team.id, warehouse_id=team.warehouse_id.id,
                    analytic_account_id=team.analytic_account_id.id)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            team_id = vals.get("team_id") or self.default_get(["team_id"]).get("team_id")
            team = self.env["crm.team"].browse(team_id)
            if not team and self._can_choose_team():
                team = self.env["crm.team"]._get_default_team_id(user_id=vals.get("user_id") or self.env.uid)
            vals.update(self._team_values(team))
        return super().create(vals_list)

    def write(self, vals):
        keys = {"team_id", "warehouse_id", "analytic_account_id"}
        if not keys.intersection(vals) and (vals.get("state") == "cancel" or
                                            all(o.state not in ("draft", "sent") for o in self)):
            return super().write(vals)
        if keys.intersection(vals) and any(o.state != "draft" for o in self):
            raise ValidationError(_("Sales Team settings can only change in Draft."))
        for order in self:
            if order.state not in ("draft", "sent"):
                super(SaleOrder, order).write(vals)
                continue
            team = self.env["crm.team"].browse(vals["team_id"]) if "team_id" in vals else order.team_id
            defaults = order._team_values(team)
            changes = {k: v for k, v in defaults.items() if order[k].id != v}
            if any(k in vals and vals[k] != defaults[k] for k in keys):
                raise ValidationError(_("Warehouse and Analytic Account must match the Sales Team."))
            super(SaleOrder, order).write({**vals, **changes})
            if "analytic_account_id" in changes:
                order._apply_header_analytic_distribution()
        return True



class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"

    @api.constrains("product_id", "product_uom_qty", "product_uom", "order_id")
    def _check_warehouse_sale_stock_constraint(self):
        self.mapped("order_id")._check_warehouse_sale_stock()

    pricelist_override_id = fields.Many2one(
        "product.pricelist",
        string="Pricelist Override",
        copy=False,
    )
    pricelist_type_id = fields.Many2one(
        "product.pricelist",
        string="Pricelist Type",
        compute="_compute_pricelist_type_id",
        inverse="_inverse_pricelist_type_id",
        store=True,
        readonly=False,
        precompute=True,
    )

    @api.depends("order_id.pricelist_id", "pricelist_override_id")
    def _compute_pricelist_type_id(self):
        for line in self:
            line.pricelist_type_id = line.pricelist_override_id or line.order_id.pricelist_id

    def _inverse_pricelist_type_id(self):
        for line in self:
            order_pricelist = line.order_id.pricelist_id
            line.pricelist_override_id = (
                line.pricelist_type_id
                if line.pricelist_type_id != order_pricelist
                else False
            )

    @api.constrains("pricelist_override_id", "pricelist_type_id", "order_id")
    def _check_pricelist_type_currency(self):
        for line in self:
            if (
                line.pricelist_type_id
                and line.order_id.currency_id
                and line.pricelist_type_id.currency_id != line.order_id.currency_id
            ):
                raise ValidationError(
                    _("The line pricelist must use the same currency as the sale order.")
                )

    @api.depends("product_id", "product_uom", "product_uom_qty", "pricelist_type_id")
    def _compute_pricelist_item_id(self):
        for line in self:
            pricelist = line.pricelist_type_id or line.order_id.pricelist_id
            if not line.product_id or line.display_type or not pricelist:
                line.pricelist_item_id = False
            else:
                line.pricelist_item_id = pricelist._get_product_rule(
                    line.product_id,
                    quantity=line.product_uom_qty or 1.0,
                    uom=line.product_uom,
                    date=line._get_order_date(),
                )

    @api.depends("product_id", "product_uom", "product_uom_qty", "pricelist_type_id")
    def _compute_price_unit(self):
        return super()._compute_price_unit()

    @api.depends("product_id", "product_uom", "product_uom_qty", "pricelist_type_id")
    def _compute_discount(self):
        return super()._compute_discount()

    def _get_pricelist_price_context(self):
        context = super()._get_pricelist_price_context()
        context["pricelist"] = self.pricelist_type_id.id or self.order_id.pricelist_id.id
        return context

    @api.onchange("pricelist_type_id")
    def _onchange_pricelist_type_id(self):
        for line in self:
            line._inverse_pricelist_type_id()
            line._check_pricelist_type_currency()
            if line.product_id and not line.display_type and not line.qty_invoiced:
                line._compute_pricelist_item_id()
                line._reset_price_unit()
                line._compute_discount()

    def _check_pricelist_type_access(self, vals):
        if (
            (vals.get("pricelist_type_id") or vals.get("pricelist_override_id"))
            and not self.env.su
            and not self.env.user.has_group("sale_team_warehouse.group_allow_pricelist_type")
        ):
            raise AccessError(_("You are not allowed to change the line pricelist."))

    @api.depends("product_id", "order_id.analytic_account_id", "display_type")
    def _compute_analytic_distribution(self):
        managed = self.filtered(lambda line: not line.display_type and
                                line.order_id.state in ("draft", "sent") and
                                line.order_id.analytic_account_id)
        super(SaleOrderLine, self - managed)._compute_analytic_distribution()
        for line in managed:
            line.analytic_distribution = line.order_id._get_header_analytic_distribution()

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._check_pricelist_type_access(vals)
            if vals.get("display_type") or not vals.get("order_id"):
                continue
            order = self.env["sale.order"].browse(vals["order_id"])
            if order.analytic_account_id:
                vals["analytic_distribution"] = order._get_header_analytic_distribution()
        lines = super().create(vals_list)
        for line, vals in zip(lines, vals_list):
            if vals.get("pricelist_type_id") and "price_unit" not in vals:
                line._compute_pricelist_item_id()
                line._reset_price_unit()
                line._compute_discount()
        return lines

    def write(self, vals):
        self._check_pricelist_type_access(vals)
        if "analytic_distribution" in vals:
            for line in self.filtered(lambda l: not l.display_type and l.state in ("draft", "sent")):
                if vals["analytic_distribution"] != line.order_id._get_header_analytic_distribution():
                    raise ValidationError(_("Analytic Distribution must match the Sales Team."))
        result = super().write(vals)
        if "pricelist_type_id" in vals and "price_unit" not in vals:
            for line in self.filtered(lambda line: line.product_id and not line.display_type and not line.qty_invoiced):
                line._compute_pricelist_item_id()
                line._reset_price_unit()
                line._compute_discount()
        return result
