from odoo import _, fields, models, tools
from odoo.exceptions import ValidationError


class CrmLead(models.Model):
    _inherit = "crm.lead"

    def website_form_input_filter(self, request, values):
        if not values.get("property_product_id"):
            return super().website_form_input_filter(request, values)
        product = self.env["product.template"]._get_enquiry_property([("product_variant_ids", "in", [values["property_product_id"]])])
        if not product:
            raise ValidationError(["property_product_id"])
        errors = []
        for name, limit in (("contact_name", 200), ("email_from", 254), ("description", 10000), ("phone", 80)):
            raw = request.params.get(name, "")
            text = raw.strip() if isinstance(raw, str) else ""
            if len(text) > limit or (name != "phone" and not text) or (name == "email_from" and not tools.email_normalize(text)):
                errors.append(name)
        kind = values.get("property_enquiry_kind") or "information"
        if kind not in ("information", "viewing"):
            errors.append("property_enquiry_kind")
        if errors:
            raise ValidationError(errors)
        # Native form extraction handles CSRF, CAPTCHA, field types and escaping.
        # Only these visitor values are accepted for a property enquiry.
        values = {key: value for key, value in values.items() if key in ("contact_name", "email_from", "phone", "description", "property_product_id")}
        values = super().website_form_input_filter(request, values)
        combination = product._get_combination_info()
        company = product.company_id or self.env.website.company_id
        values.update({
            "name": _("Viewing request — %s", product.name) if kind == "viewing" else _("Property enquiry — %s", product.name),
            "type": "opportunity", "company_id": company.id,
            "property_enquiry_kind": kind, "property_enquiry_date": fields.Datetime.now(),
            "property_enquiry_price": combination["price"], "property_enquiry_currency_id": combination["currency"].id,
        })
        owner = product.sudo().immoweb_agent_id.user_ids.filtered(lambda user: user.active and not user.share and company in user.company_ids)[:1]
        if owner:
            values["user_id"] = owner.id
        return values
