from odoo import http
from odoo.http import request


class PropertyCatalogue(http.Controller):
    @http.route("/properties", type="http", auth="public", website=True, sitemap=True)
    def properties(self, **kwargs):
        return request.redirect(request.env.ref("immoweb_website_sale.category_properties").website_url, code=302)

    @http.route("/properties/<int:property_id>/enquire", type="http", auth="public", methods=["GET"], website=True, sitemap=False)
    def property_enquiry(self, property_id, **kwargs):
        product = self.env["product.template"]._get_enquiry_property([("id", "=", property_id)])
        if not product:
            return request.not_found()
        return request.render("immoweb_website_sale.property_enquiry", {
            "product": product, "combination_info": product._get_combination_info(),
        })

    @http.route("/properties/enquiry/thanks", type="http", auth="public", methods=["GET"], website=True, sitemap=False)
    def property_enquiry_thanks(self, **kwargs):
        return request.render("immoweb_website_sale.property_enquiry_thanks")
