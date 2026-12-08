from odoo import _, fields, models
from odoo.exceptions import UserError


class CrmLead(models.Model):
    _inherit = "crm.lead"

    property_product_id = fields.Many2one(
        "product.product", string="Property", domain="[('immoweb_is_property', '=', True)]",
        check_company=True, ondelete="restrict", index=True,
    )
    property_enquiry_kind = fields.Selection([("information", "Information request"), ("viewing", "Viewing request")], string="Request", copy=False)
    property_enquiry_date = fields.Datetime(string="Enquiry received", copy=False, readonly=True)
    property_enquiry_currency_id = fields.Many2one("res.currency", string="Enquiry currency", copy=False, readonly=True)
    property_enquiry_price = fields.Monetary(string="Website price at enquiry", currency_field="property_enquiry_currency_id", copy=False, readonly=True)

    def action_open_property(self):
        self.ensure_one()
        self.check_access("read")
        product = self.property_product_id
        if not product:
            raise UserError(_("No property is linked to this opportunity."))
        product.check_access("read")
        return product.product_tmpl_id.get_record_default_action()
