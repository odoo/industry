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
