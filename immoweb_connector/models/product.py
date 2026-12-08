from babel.core import get_global

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from ..property_constants import ISO_ALPHA3, PROPERTY_TYPES

COUNTRY_ALPHA3 = {
    countries[0]: code
    for code, countries in get_global("territory_aliases").items()
    if code in ISO_ALPHA3 and len(countries) == 1
}


class ImmowebPropertyType(models.Model):
    _name = "immoweb.property.type"
    _description = "Immoweb Property Subtype"
    _order = "estate_type, name"

    name = fields.Char(required=True, translate=True)
    estate_type = fields.Selection(PROPERTY_TYPES, required=True, index=True)
    api_key = fields.Char(required=True)
    code = fields.Char(required=True)
    _code_unique = models.Constraint("UNIQUE(estate_type, code)", "Property subtype codes must be unique within each category.")


class ProductTemplate(models.Model):
    _inherit = "product.template"

    immoweb_is_property = fields.Boolean(string="Property listing", index=True)
    immoweb_publish = fields.Boolean(string="Publish on Immoweb", copy=False, index=True)
    immoweb_transaction = fields.Selection([("BUY", "For sale"), ("RENT", "For rent")], default="BUY", string="Transaction")
    immoweb_estate_type = fields.Selection(PROPERTY_TYPES, default="HOUSE", string="Property category")
    immoweb_subtype_id = fields.Many2one(
        "immoweb.property.type", string="Property type", ondelete="restrict",
        domain="[('estate_type', '=', immoweb_estate_type)]",
        default=lambda self: self.env.ref("immoweb_connector.property_type_house_house", raise_if_not_found=False),
    )
    immoweb_market_status = fields.Selection([
        ("available", "Available"), ("reserved", "Reserved"), ("sold", "Sold"), ("rented", "Rented"),
    ], default="available", string="Availability", help="Sold and rented properties are withdrawn from Immoweb.")
    immoweb_language = fields.Selection([("en", "English"), ("fr", "French"), ("nl", "Dutch")],
        default=lambda self: self.env.lang[:2] if self.env.lang and self.env.lang[:2] in ("fr", "nl") else "en", string="Listing language")
    immoweb_street = fields.Char(string="Street")
    immoweb_house_number = fields.Char(string="House number")
    immoweb_box = fields.Char(string="Box / unit")
    immoweb_zip = fields.Char(string="Postal code")
    immoweb_city = fields.Char(string="City")
    immoweb_country_id = fields.Many2one("res.country", string="Country", default=lambda self: self.env.ref("base.be"))
    immoweb_show_address = fields.Boolean(string="Show exact address", default=True)
    immoweb_floor = fields.Integer(string="Floor")
    immoweb_living_area = fields.Integer(string="Living / usable area (m²)")
    immoweb_land_area = fields.Integer(string="Land area (m²)")
    immoweb_bedrooms = fields.Integer(string="Bedrooms")
    immoweb_bathrooms = fields.Integer(string="Bathrooms")
    immoweb_rooms = fields.Integer(string="Rooms")
    immoweb_facades = fields.Integer(string="Facades", default=2)
    immoweb_condition = fields.Selection([
        ("FIRST_TIME_USED", "New build"), ("WELL_KEPT", "Good condition"),
        ("REFURBISHED", "Refurbished"), ("FULLY_RENOVATED", "Fully renovated"),
        ("NEED_OF_RENOVATION", "To renovate"), ("TO_RESTORE", "To restore"),
        ("TO_REFURBISH", "To refurbish"), ("CASCO", "Shell / casco"),
    ], string="Building condition")
    immoweb_year = fields.Integer(string="Year of construction")
    immoweb_charges = fields.Monetary(string="Monthly charges", currency_field="currency_id")
    immoweb_cadastral_income = fields.Integer(string="Cadastral income (EUR)")
    immoweb_has_epc = fields.Boolean(string="Energy certificate available")
    immoweb_epc_number = fields.Char(string="Certificate reference")
    immoweb_epc_label = fields.Selection([(label, label) for label in ["A++", "A+", "A", "B", "C", "D", "E", "F", "G", "X"]], string="EPC / PEB label")
    immoweb_epc_consumption = fields.Integer(string="Primary energy (kWh/m²/year)")
    immoweb_epc_total = fields.Integer(string="Total energy (kWh/year)")
    immoweb_co2 = fields.Integer(string="CO₂ (kg/m²/year)", help="Zero and negative emissions are supported by Immoweb.")
    immoweb_agent_id = fields.Many2one("res.partner", string="Contact agent", default=lambda self: self.env.user.partner_id)
    immoweb_image_ids = fields.One2many("immoweb.product.image", "product_tmpl_id", string="Additional property photos")
    immoweb_ready = fields.Boolean(compute="_compute_immoweb_readiness")
    immoweb_issues = fields.Text(compute="_compute_immoweb_readiness", string="To complete")
    immoweb_state = fields.Selection([
        ("draft", "Draft"), ("ready", "Ready to publish"), ("paused", "Publishing disabled"),
        ("queued", "Update queued"), ("waiting", "Processing at Immoweb"), ("synced", "Published"),
        ("withdrawn", "Withdrawn"), ("error", "Needs attention"), ("uncertain", "Request outcome unknown"),
    ], compute="_compute_immoweb_state", string="Immoweb status")
    immoweb_last_error = fields.Text(compute="_compute_immoweb_state", string="Synchronization message")
    immoweb_listing_url = fields.Char(compute="_compute_immoweb_state", string="Immoweb listing")
    immoweb_binding_id = fields.Many2one("immoweb.binding", compute="_compute_immoweb_state", groups="base.group_system")
    # Read these snapshots with the computed binding; it has no stored inverse.
    immoweb_boost_enabled = fields.Boolean(string="Rocket Boost enabled", related="immoweb_binding_id.backend_id.boost_enabled", depends=["immoweb_binding_id"], groups="base.group_system")
    immoweb_boost_state = fields.Selection(string="Rocket Boost status", related="immoweb_binding_id.boost_state", depends=["immoweb_binding_id"], groups="base.group_system")
    immoweb_boost_start = fields.Datetime(related="immoweb_binding_id.boost_start", depends=["immoweb_binding_id"], groups="base.group_system")
    immoweb_boost_end = fields.Datetime(related="immoweb_binding_id.boost_end", depends=["immoweb_binding_id"], groups="base.group_system")
    immoweb_boost_checked_at = fields.Datetime(related="immoweb_binding_id.boost_checked_at", depends=["immoweb_binding_id"], groups="base.group_system")
    immoweb_boost_message = fields.Text(related="immoweb_binding_id.boost_message", depends=["immoweb_binding_id"], groups="base.group_system")

    @api.onchange("immoweb_is_property")
    def _onchange_immoweb_is_property(self):
        if self.immoweb_is_property:
            self.company_id = self.company_id or self.env.company
            self.sale_ok = True
        else:
            self.immoweb_publish = False

    @api.onchange("immoweb_estate_type")
    def _onchange_immoweb_estate_type(self):
        if self.immoweb_subtype_id.estate_type != self.immoweb_estate_type:
            types = self.env["immoweb.property.type"]
            default = types.search([("estate_type", "=", self.immoweb_estate_type), ("code", "=", self.immoweb_estate_type)], limit=1)
            self.immoweb_subtype_id = default or types.search([("estate_type", "=", self.immoweb_estate_type)], limit=1)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("immoweb_is_property") and not vals.get("company_id"):
                vals["company_id"] = self.env.company.id
        return super().create(vals_list)

    def _immoweb_configuration_issues(self):
        self.ensure_one()
        if not self.immoweb_is_property:
            return []
        issues = []
        if not self.company_id:
            issues.append(_("Select the company that owns this product."))
        if not self.sale_ok:
            issues.append(_("Enable Sales for this product."))
        if len(self.with_context(active_test=False).product_variant_ids) > 1:
            issues.append(_("Use one product variant per property."))
        if self.list_price <= 0:
            issues.append(_("Set a positive sales price or monthly rent."))
        if not self.immoweb_transaction or not self.immoweb_subtype_id or self.immoweb_subtype_id.estate_type != self.immoweb_estate_type:
            issues.append(_("Select the transaction, property category and matching property type."))
        if not self.description_sale:
            issues.append(_("Write the listing description."))
        if not self.immoweb_country_id or self.immoweb_country_id.code not in COUNTRY_ALPHA3:
            issues.append(_("Select a country supported by Immoweb."))
        if not self.immoweb_zip:
            issues.append(_("Enter the postal code."))
        if self.immoweb_estate_type not in ("PLOT", "AGRICULTURE_FORESTRY") and (not self.immoweb_street or not self.immoweb_house_number):
            issues.append(_("Enter the street and house number."))
        if self.immoweb_estate_type in ("PLOT", "AGRICULTURE_FORESTRY") and self.immoweb_land_area <= 0:
            issues.append(_("Enter the land area."))
        if self.immoweb_has_epc and (not self.immoweb_epc_number or not self.immoweb_epc_label):
            issues.append(_("Enter the energy certificate reference and label."))
        return issues

    @api.depends("immoweb_is_property", "company_id", "sale_ok", "product_variant_ids", "list_price", "immoweb_transaction",
        "immoweb_estate_type", "immoweb_subtype_id", "description_sale", "immoweb_country_id", "immoweb_zip",
        "immoweb_street", "immoweb_house_number", "immoweb_land_area", "immoweb_has_epc", "immoweb_epc_number", "immoweb_epc_label")
    def _compute_immoweb_readiness(self):
        for product in self:
            issues = product._immoweb_configuration_issues()
            product.immoweb_ready = product.immoweb_is_property and not issues
            product.immoweb_issues = "\n".join(issues)

    @api.depends("immoweb_is_property", "immoweb_publish", "immoweb_ready", "product_variant_ids", "company_id", "immoweb_market_status")
    def _compute_immoweb_state(self):
        bindings = self.env["immoweb.binding"].sudo().search([
            ("res_id", "in", self.product_variant_ids.ids),
        ])
        linked = {(item.res_id, item.company_id.id): item for item in bindings}
        backends = self.env["immoweb.backend"].sudo().search([("company_id", "in", self.company_id.ids)])
        by_company = {item.company_id.id: item for item in backends}
        for product in self:
            binding = linked.get((product.product_variant_id.id, product.company_id.id))
            product.immoweb_binding_id = binding or False
            backend = by_company.get(product.company_id.id)
            product.immoweb_listing_url = binding.listing_url if binding else False
            product.immoweb_last_error = binding.last_error if binding else False
            if not product.immoweb_is_property:
                state = "draft"
            elif binding and (not backend or not backend.enabled) and (binding.dirty or product.immoweb_publish):
                state = "paused"
            elif binding:
                state = binding.state
            elif product.immoweb_publish and (not backend or not backend.enabled):
                state = "paused"
            elif not product.immoweb_ready:
                state = "draft"
            else:
                state = "ready"
            product.immoweb_state = state

    def action_refresh_immoweb_boost(self):
        self.ensure_one()
        return self.immoweb_binding_id.action_refresh_boost()

    def action_activate_immoweb_boost(self):
        self.ensure_one()
        return self.immoweb_binding_id.action_open_boost_activation()

    @api.constrains("immoweb_is_property", "immoweb_publish", "company_id", "sale_ok", "list_price", "description_sale",
        "attribute_line_ids", "immoweb_transaction", "immoweb_estate_type", "immoweb_subtype_id", "immoweb_country_id",
        "immoweb_zip", "immoweb_street", "immoweb_house_number", "immoweb_land_area", "immoweb_has_epc", "immoweb_epc_number", "immoweb_epc_label")
    def _check_immoweb_product(self):
        for product in self:
            if product.immoweb_publish:
                if not product.immoweb_is_property:
                    raise ValidationError(_("Mark the product as a property listing before publishing it."))
                issues = product._immoweb_configuration_issues()
                if issues:
                    raise ValidationError(_("Complete this property before publishing:\n%s", "\n".join(issues)))

    @api.constrains("immoweb_living_area", "immoweb_land_area", "immoweb_bedrooms", "immoweb_bathrooms", "immoweb_rooms",
        "immoweb_facades", "immoweb_charges", "immoweb_cadastral_income", "immoweb_epc_consumption", "immoweb_epc_total")
    def _check_immoweb_quantities(self):
        for product in self.filtered("immoweb_is_property"):
            for name in ("immoweb_living_area", "immoweb_land_area", "immoweb_bedrooms", "immoweb_bathrooms", "immoweb_rooms",
                "immoweb_facades", "immoweb_charges", "immoweb_cadastral_income", "immoweb_epc_consumption", "immoweb_epc_total"):
                if product[name] < 0:
                    raise ValidationError(_("Property areas, counts, charges and energy consumption cannot be negative."))

class ProductProduct(models.Model):
    _inherit = "product.product"

    def _immoweb_euro_amount(self, amount):
        self.ensure_one()
        company = self.company_id
        euro = self.env.ref("base.EUR")
        currency = self.with_company(company).currency_id
        date = fields.Date.context_today(self)
        if currency != euro and not (currency | euro)._get_rates(company, date).get(euro.id, (0, None))[1]:
            raise ValidationError(_("Configure a EUR exchange rate in Accounting before publishing this product."))
        return int(round(currency._convert(amount, euro, company, date, round=False)))

    def _immoweb_payload(self, binding):
        self.ensure_one()
        issues = self.product_tmpl_id._immoweb_configuration_issues()
        if issues:
            raise ValidationError("\n".join(issues))
        product = self.with_company(self.company_id)
        lang = product.immoweb_language or "en"
        languages = {"fr": ["fr_BE", "fr_FR"], "nl": ["nl_BE", "nl_NL"], "en": ["en_US", "en_GB"]}
        active_lang = self.env["res.lang"].sudo().search([("code", "in", languages[lang])], limit=1)
        if active_lang:
            product = product.with_context(lang=active_lang.code)
        taxes = product.taxes_id._filter_taxes_by_company(product.company_id)
        tax_amounts = taxes.compute_all(product.lst_price, product.currency_id, 1, product=product)
        amount = product._immoweb_euro_amount(tax_amounts["total_excluded"])
        if product.immoweb_transaction == "BUY":
            buy = {"price": {"amount": amount}}
            if product.immoweb_country_id.code == "BE":
                buy["countrySpecific"] = {"be": {"isSubjectToVat": any(tax.get("amount", 0) > 0 for tax in tax_amounts["taxes"])}}
                if product.immoweb_cadastral_income:
                    buy["countrySpecific"]["be"]["cadastralIncome"] = {"amount": product.immoweb_cadastral_income}
            if product.immoweb_estate_type in ("PLOT", "AGRICULTURE_FORESTRY"):
                buy["pricePerSqUnit"] = {"amount": int(round(amount / product.immoweb_land_area))}
            prices = {"buy": buy}
        else:
            rent = {"baseRent": {"amount": amount}, "operatingCosts": {"amount": product._immoweb_euro_amount(product.immoweb_charges)}}
            if product.immoweb_estate_type in ("OFFICE", "STORAGE_PRODUCTION", "TRADING", "GASTRONOMY_HOTEL"):
                rent["baseRentPerYear"] = {"amount": amount * 12}
            prices = {"rent": rent}
        subtype = product.immoweb_subtype_id
        payload = {
            "distributionType": product.immoweb_transaction,
            "estateType": product.immoweb_estate_type,
            "estateSubType": {subtype.api_key: subtype.code},
            "location": {
                "country": COUNTRY_ALPHA3[product.immoweb_country_id.code],
                "postalcode": product.immoweb_zip, "showAddress": product.immoweb_show_address,
                "floorNumber": product.immoweb_floor,
            },
            "prices": prices,
            "texts": {"headline": {lang: product.name[:128]}, "description": {lang: product.description_sale}},
            "publication": {"isActive": True},
            "structure": {"rooms": {
                "numberOfBedRooms": product.immoweb_bedrooms,
                "numberOfBathRooms": product.immoweb_bathrooms,
                "numberOfRooms": product.immoweb_rooms,
            }, "building": {"numberOfFacades": product.immoweb_facades}},
        }
        for field, key in [("immoweb_street", "street"), ("immoweb_house_number", "houseNumber"), ("immoweb_box", "unit"), ("immoweb_city", "city")]:
            if product[field]:
                payload["location"][key] = product[field]
        spaces = {}
        if product.immoweb_living_area:
            spaces["usableFloorSpace"] = product.immoweb_living_area
        if product.immoweb_land_area:
            spaces["plotSpace"] = product.immoweb_land_area
        if spaces:
            payload["spaces"] = spaces
        conditions = {}
        if product.immoweb_condition:
            conditions["buildState"] = product.immoweb_condition
        if product.immoweb_year:
            conditions["yearOfConstruction"] = product.immoweb_year
        if conditions:
            payload["conditions"] = conditions
        if product.immoweb_market_status == "reserved":
            payload["management"] = {"marketStatus": "RESERVED"}
        if product.immoweb_has_epc and product.immoweb_country_id.code == "BE":
            certificate = {"certificateNumber": product.immoweb_epc_number, "efficiencyClass": product.immoweb_epc_label,
                "primaryEnergyConsumption": product.immoweb_epc_consumption, "GHGEmission": product.immoweb_co2}
            if product.immoweb_epc_total:
                certificate["theoreticalEnergyConsumption"] = product.immoweb_epc_total
            payload["energy"] = {"countrySpecific": {"be": {"energyCertificate": certificate}}}
        agent = product.immoweb_agent_id
        if agent:
            agent_values = {"offererId": str(agent.id), "name": agent.name}
            if agent.email:
                agent_values["email"] = agent.email
            if agent.phone:
                agent_values["phone"] = agent.phone
            payload["contact"] = {"agent": agent_values}
        payload["media"] = {"pictures": self.env["immoweb.media"]._urls(binding, product._immoweb_photo_values())}
        return payload

    def _immoweb_photo_values(self):
        self.ensure_one()
        return [self.image_1920, *self.product_tmpl_id.immoweb_image_ids.mapped("image_1920")]


class ImmowebProductImage(models.Model):
    _name = "immoweb.product.image"
    _description = "Property Product Photo"
    _inherit = "image.mixin"
    _order = "sequence, id"

    name = fields.Char(string="Caption", required=True)
    sequence = fields.Integer(default=10)
    product_tmpl_id = fields.Many2one("product.template", required=True, ondelete="cascade", index=True)
