# Part of Odoo. See LICENSE file for full copyright and licensing details.

from dateutil.relativedelta import relativedelta
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from odoo import Command, fields


@tagged("post_install", "-at_install")
class IndustryRealEstateActionServerTestCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.tenant = cls.env["res.partner"].create({"name": "Tenant partner"})
        cls.property = cls.env["x_property"].create({"x_name": "Apartment property"})
        cls.plan = cls.env["sale.subscription.plan"].create({
            "name": "Monthly plan",
            "billing_period_value": 1,
            "billing_period_unit": "month",
        })
        cls.rent = cls.env["product.product"].create({
            "name": "Rent product",
            "type": "service",
            "recurring_invoice": True,
        })

    def test_add_tenant_without_subscription_start_date(self):
        order = self.env["sale.order"].create({
            "partner_id": self.tenant.id,
            "x_property_id": self.property.id,
            "plan_id": self.plan.id,
            "end_date": fields.Date.today() + relativedelta(years=1),
            "order_line": [Command.create({"product_id": self.rent.id})],
        })
        self.assertFalse(order.start_date)

        order.action_confirm()
        self.assertTrue(order.start_date)

        tenant_line = self.env["x_stake_holder"].search([("x_type", "=", "tenant"), ("x_property_id", "=", self.property.id)])
        self.assertRecordValues(tenant_line, [{
            "x_stake_holder": self.tenant.id,
            "x_type": "tenant",
            "x_start_date": order.start_date,
            "x_end_date": order.end_date,
        }])

        start_date = tenant_line.x_start_date
        order.start_date = False
        self.assertEqual(tenant_line.x_start_date, start_date)

    def test_distribute_costs_to_current_tenant_by_default(self):
        today = fields.Date.today()
        previous_tenant = self.env["res.partner"].create({"name": "Previous tenant partner"})
        self.env["x_stake_holder"].create({
            "x_property_id": self.property.id,
            "x_stake_holder": previous_tenant.id,
            "x_type": "tenant",
            "x_start_date": today - relativedelta(years=1),
            "x_end_date": today - relativedelta(months=1, days=1),
        })
        tenant_line = self.env["x_stake_holder"].create({
            "x_property_id": self.property.id,
            "x_stake_holder": self.tenant.id,
            "x_type": "tenant",
            "x_start_date": today - relativedelta(months=1),
        })
        distribution_key = self.env["x_distribution_key"].create({
            "x_name": "Common charges",
            "x_company_id": self.env.company.id,
            "x_based_on": "Shares",
            "x_ratio_ids": [Command.create({"x_property_ratios": self.property.id, "x_ratio": 100.0})],
        })
        bill = self.env["account.move"].create({
            "move_type": "in_invoice",
            "partner_id": self.env["res.partner"].create({"name": "Cleaning company"}).id,
            "x_distribution_key": distribution_key.id,
            "invoice_line_ids": [Command.create({"name": "Cleaning", "price_unit": 100.0})],
        })
        self.assertEqual(bill.x_distribution_perimeter, "tenant", "Costs should be distributed to tenants by default.")

        self.env.ref("property_assets_distribution.ir_actions_server_distribute_costs").with_context(
            active_model="account.move",
            active_id=bill.id,
            active_ids=bill.ids,
        ).run()
        self.assertEqual(
            bill.invoice_line_ids.analytic_distribution,
            {str(tenant_line.x_account.id): 100.0},
            "Without period, costs should be distributed to the current tenant.",
        )
