from odoo import api, models


class Website(models.Model):
    _inherit = "website"

    def _prevent_product_sale(self, product_or_template, is_zero_price_product):
        if product_or_template.immoweb_is_property:
            return True
        return super()._prevent_product_sale(product_or_template, is_zero_price_product)

    @api.model_create_multi
    def create(self, vals_list):
        websites = super().create(vals_list)
        if self.env.ref("immoweb_website_sale.category_properties", raise_if_not_found=False):
            websites._ensure_property_menu()
        return websites

    def _ensure_property_menu(self):
        for website in self.sudo():
            if website.menu_id and not self.env["website.menu"].search_count([("website_id", "=", website.id), ("url", "=", "/properties")]):
                self.env["website.menu"].sudo().create({
                    "name": "Properties", "url": "/properties", "website_id": website.id,
                    "parent_id": website.menu_id.id, "sequence": 30,
                })
