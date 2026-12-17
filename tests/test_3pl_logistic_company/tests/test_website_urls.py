# Part of Odoo. See LICENSE file for full copyright and licensing details.

from lxml import html

from odoo import Command
from odoo.tests import HttpCase


class UrlsWebsiteTestCase(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user_1 = cls.env['res.users'].create([{
            'name': 'Test User 1',
            'login': 'test_user_1',
            'partner_id': cls.env['res.partner'].create([{
                'name': 'Test Partner 1',
                'email': 'test1@example.com',
            }]).id,
            'group_ids': [Command.link(cls.env.ref('base.group_portal').id)],
        }])

    def test_products_stock_portal_open(self):
        with self.assertLogs(level="WARNING"):
            response = self.url_open('/website/action/products')
        self.assertEqual(response.status_code, 403, 'The request should be forbidden when no user is authenticated.')
        self.authenticate('test_user_1', '')
        response = self.url_open('/website/action/products')
        self.assertEqual(response.status_code, 200, 'The request should be successful for authenticated user.')

    def test_products_stock_portal_content(self):
        second_company = self.env.ref('base_industry_data.res_partner_32')
        owned_product, other_product, ownerless_product = self.env['product.product'].create([
            {'name': name, 'is_storable': True, 'tracking': 'lot', 'use_expiration_date': True}
            for name in ('Second Company Product', 'Other Company Product', 'Ownerless Product')
        ])
        lot = self.env['stock.lot'].create({
            'name': 'LOT-PORTAL',
            'product_id': owned_product.id,
            'expiration_date': '2099-12-31 10:00:00',
        })
        package = self.env['stock.package'].create({'name': 'PACK-PORTAL'})
        location = self.env.ref('stock.stock_location_stock')
        self.env['stock.quant'].create([{
            'product_id': owned_product.id,
            'location_id': location.id,
            'owner_id': second_company.id,
            'lot_id': lot.id,
            'package_id': package.id,
            'quantity': 10,
            'reserved_quantity': 3,
        }, {
            'product_id': other_product.id,
            'location_id': location.id,
            'owner_id': self.user_1.partner_id.id,
            'quantity': 10,
        }, {
            'product_id': ownerless_product.id,
            'location_id': location.id,
            'quantity': 10,
        }])

        self.authenticate('portal@portal.com', 'portal')
        response = self.url_open('/website/action/products')
        self.assertEqual(response.status_code, 200)

        page = html.fromstring(response.text)
        headers = [th.text_content().strip() for th in page.xpath('//table/thead//th')]
        rows = [
            dict(zip(headers, [td.text_content().strip() for td in tr.xpath('./td')]))
            for tr in page.xpath('//table//tr[td]')
        ]
        self.assertEqual([row for row in rows if row['Display Name'] == owned_product.display_name], [{
            'Display Name': 'Second Company Product',
            'Lot': 'LOT-PORTAL',
            'Expiration date': '2099-12-31 10:00:00',
            'Available quantity': '7.0',
            'Reserved quantity': '3.0',
            'Uom': owned_product.uom_id.name,
            'Packages': 'PACK-PORTAL',
        }], 'The stock of the logged in company should be displayed with the right values.')

        displayed_products = {row['Display Name'] for row in rows}
        self.assertNotIn(other_product.display_name, displayed_products, 'The stock of another company should not be displayed.')
        self.assertNotIn(ownerless_product.display_name, displayed_products, 'The stock without owner should not be displayed.')
