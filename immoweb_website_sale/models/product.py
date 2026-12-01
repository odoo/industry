from odoo import _, api, fields, models, Command

from odoo.fields import Domain
from odoo.addons.immoweb_connector.property_constants import PROPERTY_TYPES


class ProductTemplate(models.Model):
    _inherit = "product.template"

    def _property_enquiry_url(self):
        self.ensure_one()
        return f"/properties/{self.id}/enquire"

    @api.model
    def _get_enquiry_property(self, domain):
        website = self.env.website
        if not website.has_ecommerce_access():
            return self.browse()
        return self.search(Domain.AND([
            website.sale_product_domain(), domain,
            [("immoweb_is_property", "=", True), ("is_published", "=", True)],
        ]), limit=1)

    @api.model_create_multi
    def create(self, vals_list):
        products = super().create(vals_list)
        products.filtered("immoweb_is_property")._sync_property_categories()
        return products

    def write(self, vals):
        result = super().write(vals)
        if not self.env.context.get("property_category_sync") and {"immoweb_is_property", "immoweb_estate_type"}.intersection(vals):
            self._sync_property_categories()
        return result

    def _sync_property_categories(self):
        root = self.env.ref("immoweb_website_sale.category_properties", raise_if_not_found=False)
        if not root:
            return
        categories = {
            kind: self.env.ref(f"immoweb_website_sale.category_{kind.lower()}", raise_if_not_found=False)
            for kind, _label in PROPERTY_TYPES
        }
        managed = root
        for category in categories.values():
            if category:
                managed |= category
        for product in self.sudo():
            target = product.public_categ_ids - managed
            if product.immoweb_is_property:
                target |= root
                if category := categories.get(product.immoweb_estate_type):
                    target |= category
            if target != product.public_categ_ids:
                product.with_context(property_category_sync=True).write({"public_categ_ids": [Command.set(target.ids)]})

    def _website_show_quick_add(self, product=None):
        if self.immoweb_is_property:
            return False
        return super()._website_show_quick_add(product)

    @api.model
    def _search_get_detail(self, website, order, options):
        result = super()._search_get_detail(website, order, options)
        result["search_fields"] = [*result["search_fields"], "immoweb_city", "immoweb_zip", "immoweb_subtype_id.name"]
        return result

    def _website_property_sections(self):
        """Public listing fields only; values are read live from the product."""
        self.ensure_one()
        if not self.immoweb_is_property:
            return []

        def label(field):
            selection = self._fields[field].get_description(self.env).get("selection", [])
            return dict(selection).get(self[field], self[field])

        details = [(_("Property type"), self.immoweb_subtype_id.name)]
        if self.immoweb_living_area:
            details.append((_("Usable area"), f"{self.immoweb_living_area} m²"))
        if self.immoweb_land_area:
            details.append((_("Land area"), f"{self.immoweb_land_area} m²"))
        if self.immoweb_estate_type in ("HOUSE", "APARTMENT", "SENIOR"):
            details += [(_("Bedrooms"), str(self.immoweb_bedrooms)), (_("Bathrooms"), str(self.immoweb_bathrooms))]
        if self.immoweb_rooms:
            details.append((_("Rooms"), str(self.immoweb_rooms)))
        if self.immoweb_estate_type == "APARTMENT":
            details.append((_("Floor"), str(self.immoweb_floor) if self.immoweb_floor else _("Ground floor")))
        if self.immoweb_facades and self.immoweb_estate_type not in ("PLOT", "AGRICULTURE_FORESTRY"):
            details.append((_("Facades"), str(self.immoweb_facades)))
        if self.immoweb_condition:
            details.append((_("Condition"), label("immoweb_condition")))
        if self.immoweb_year:
            details.append((_("Year of construction"), str(self.immoweb_year)))
        if self.immoweb_cadastral_income and self.immoweb_transaction == "BUY":
            details.append((_("Cadastral income"), f"€{self.immoweb_cadastral_income}"))
        sections = [(_("Property details"), details)]
        if self.immoweb_has_epc:
            energy = [
                (_("EPC / PEB label"), self.immoweb_epc_label),
                (_("Primary energy consumption"), f"{self.immoweb_epc_consumption} kWh/m²/year"),
                (_("CO₂ emissions"), f"{self.immoweb_co2} kg/m²/year"),
            ]
            if self.immoweb_epc_number:
                energy.append((_("Certificate reference"), self.immoweb_epc_number))
            if self.immoweb_epc_total:
                energy.append((_("Total energy consumption"), f"{self.immoweb_epc_total} kWh/year"))
            sections.append((_("Energy certificate"), energy))
        return sections


class ProductProduct(models.Model):
    _inherit = "product.product"

    def _is_add_to_cart_allowed(self):
        self.ensure_one()
        return False if self.immoweb_is_property else super()._is_add_to_cart_allowed()

    def _immoweb_photo_values(self):
        if not self.immoweb_is_property:
            return super()._immoweb_photo_values()
        gallery = self.product_tmpl_id.product_template_image_ids.sorted("sequence").filtered(lambda image: not image.video_url and image.image_1920)
        return gallery.mapped("image_1920") if gallery else [self.image_1920]


class ProductImage(models.Model):
    _inherit = "product.image"

    property_legacy_image_id = fields.Many2one("immoweb.product.image", copy=False, ondelete="set null", groups="base.group_system")
