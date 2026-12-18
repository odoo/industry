from odoo import Command

from .constructiondev_case import ConstructionDevCase


class DeliverySourceFromSOTestCase(ConstructionDevCase):
    def setUp(self):
        super().setUp()
        self.partner_1.x_ws_location_id = self.env['stock.location'].create({
            'name': 'Test Worksite',
            'usage': 'internal',
            'location_id': self.env.ref('construction_developer.stock_location_worksites').id,
        })

    def test_delivery_picking_source_set_from_so_worksite(self):
        """Tests 'automation_on_picking_creation' (so_confirm_link_stock.xml)"""
        goods_picking_type = self.env.ref('construction_developer.stock_picking_type_on_site_consumption_goods')
        so = self.env['sale.order'].create({'partner_id': self.partner_1.id})

        picking = self.env['stock.picking'].create({
            'partner_id': self.partner_1.id,
            'picking_type_id': goods_picking_type.id,
            'sale_id': so.id,
            'location_dest_id': self.env.ref('stock.stock_location_customers').id,
        })
        self.assertEqual(
            picking.location_id, self.partner_1.x_ws_location_id,
            "The delivery's source should be the customer's specific worksite location, not the picking type's generic default",
        )

    def test_delivery_picking_source_untouched_without_so(self):
        """Tests the filter_domain guard of 'automation_on_picking_creation': a picking with no linked SO
        should keep its default source location"""
        goods_picking_type = self.env.ref('construction_developer.stock_picking_type_on_site_consumption_goods')

        picking = self.env['stock.picking'].create({
            'partner_id': self.partner_1.id,
            'picking_type_id': goods_picking_type.id,
            'location_dest_id': self.env.ref('stock.stock_location_customers').id,
        })
        self.assertEqual(
            picking.location_id, goods_picking_type.default_location_src_id,
            "Without a linked SO, the picking should keep the picking type's default source location",
        )


class WorksiteLocationCreationTestCase(ConstructionDevCase):
    def test_so_confirm_creates_worksite_location_with_bom_sol(self):
        """Tests 'automation_create_delivery_location_on_so_confirm' (so_worksite_loc/bridge_so_bom_cost_updates.xml)
        actually creates the worksite location when the SO has a SOL with a BOM.

        NB: writes 'state' directly instead of calling 'action_confirm()' to keep this test focused on the
        location-creation automation, without also triggering the MO/procurement chain."""
        so = self.env['sale.order'].create({
            'partner_id': self.partner_1.id,
            'order_line': [Command.create({
                'product_id': self.bom_product_1.id,
                'product_uom_qty': 1,
                'x_bom_id': self.bom_1.id,
            })],
        })
        self.assertTrue(so.x_any_sol_bom, "Sanity check: this SO has a line with a BOM")
        self.assertEqual(so.partner_shipping_id, self.partner_1, "Sanity check: no separate delivery address")
        self.assertFalse(self.partner_1.x_ws_location_id)

        so.write({'state': 'sale'})

        location = self.partner_1.x_ws_location_id
        self.assertTrue(location, "A worksite location should have been created for the partner")
        self.assertEqual(
            location.location_id.location_id, self.env.ref('construction_developer.stock_location_worksites'),
            "The worksite location should be created under the Worksites parent location",
        )
        self.assertEqual(location.warehouse_id.name, f"WS - {self.partner_1.name}", "The worksite warehouse should be named after the partner")
        self.assertEqual(location.usage, 'internal')
        self.assertTrue(location.replenish_location, "The worksite location should be replenishable")
        self.assertEqual(location.warehouse_id.code, "WSTESTPARTNER1", "The short name should be WS + uppercased name")
        self.assertEqual(location.location_id.name, location.warehouse_id.name, "The warehouse location should take the warehouse name")
        self.assertEqual(location.location_id.barcode, "WSTESTPARTNER1", "The warehouse location barcode should be the short name")
        self.assertEqual(location.barcode, "WSTESTPARTNER1STOCK", "The stock location barcode should be the short name + STOCK")
        self.assertFalse(self.env['stock.picking.type'].search([('warehouse_id', '=', location.warehouse_id.id)]), "The worksite operation types should be archived")
        self.assertEqual(self.partner_1.property_stock_customer, self.env.ref('stock.stock_location_customers'), "The partner should still deliver to customers")

    def test_so_confirm_worksite_warehouse_name_fallback_without_partner_name(self):
        """Tests 'automation_create_delivery_location_on_so_confirm' falls back on the display name
        for a delivery address without a name of its own, and suffixes the short name and name on clash"""
        company = self.env['res.partner'].create({'name': 'Test Company', 'is_company': True})
        delivery = self.env['res.partner'].create({'parent_id': company.id, 'type': 'delivery'})
        code = 'WS' + ''.join(c for c in delivery.display_name.upper() if c.isalnum())
        self.env['stock.warehouse'].create({'name': f"WS - {delivery.display_name}", 'code': code})
        so = self.env['sale.order'].create({
            'partner_id': company.id,
            'partner_shipping_id': delivery.id,
            'order_line': [Command.create({
                'product_id': self.bom_product_1.id,
                'product_uom_qty': 1,
                'x_bom_id': self.bom_1.id,
            })],
        })

        so.write({'state': 'sale'})

        warehouse = delivery.x_ws_location_id.warehouse_id
        self.assertEqual(warehouse.name, f"WS - {delivery.display_name} (2)", "The worksite warehouse should be named after the delivery address display name, suffixed as it is taken")
        self.assertEqual(warehouse.code, f"{code}2", "The short name should use the display name, suffixed as it is taken")

    def test_so_confirm_creates_worksite_location_without_any_bom_sol(self):
        """Tests 'automation_create_delivery_location_on_so_confirm' (so_worksite_loc/bridge_so_bom_cost_updates.xml)
        also creates a worksite warehouse for a SO without any BOM line, so its delivery does not take
        the goods from another customer's worksite in the WS warehouse"""
        no_bom_product = self.env['product.product'].create({'name': "No BOM product"})
        so = self.env['sale.order'].create({
            'partner_id': self.partner_1.id,
            'order_line': [Command.create({'product_id': no_bom_product.id, 'product_uom_qty': 1})],
        })
        self.assertFalse(so.x_any_sol_bom, "Sanity check: no line on this SO has a BOM")

        so.write({'state': 'sale'})
        self.assertEqual(
            self.partner_1.x_ws_location_id.warehouse_id.name, f"WS - {self.partner_1.name}",
            "A worksite warehouse should have been created even though no SOL has a BOM",
        )

    def test_goods_delivery_source_untouched_without_worksite_location(self):
        """A picking can be linked to a SO whose delivery address has no 'x_ws_location_id' yet.
        'automation_on_picking_creation' (so_confirm_link_stock.xml) must therefore not try to apply
        a worksite location in that case - it used to unconditionally force the delivery's required
        'location_id' to False (since x_ws_location_id was empty), which the database rejected and blew up
        'action_confirm()' entirely for such a SO. Its filter_domain now also requires
        'sale_id.partner_shipping_id.x_ws_location_id' to be set before touching the picking."""
        goods_picking_type = self.env.ref('construction_developer.stock_picking_type_on_site_consumption_goods')
        so = self.env['sale.order'].create({'partner_id': self.partner_1.id})
        self.assertFalse(self.partner_1.x_ws_location_id, "Sanity check: no worksite location exists for this partner")

        picking = self.env['stock.picking'].create({
            'partner_id': self.partner_1.id,
            'picking_type_id': goods_picking_type.id,
            'sale_id': so.id,
            'location_dest_id': self.env.ref('stock.stock_location_customers').id,
        })
        self.assertEqual(
            picking.location_id, goods_picking_type.default_location_src_id,
            "Without a worksite location to apply, the picking should keep the picking type's default source",
        )
