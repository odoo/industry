import re
from datetime import datetime
from zoneinfo import ZoneInfo

from odoo import _, fields, models
from odoo.exceptions import UserError

from ..api_client import ImmowebClient, ImmowebError


class ImmowebBoostConsumption(models.TransientModel):
    _name = "immoweb.boost.consumption"
    _description = "Immoweb Rocket Boost Consumption"

    backend_id = fields.Many2one("immoweb.backend", required=True, readonly=True)
    month = fields.Char(required=True, default=lambda self: datetime.now(ZoneInfo("Europe/Brussels")).strftime("%Y-%m"))
    checked_at = fields.Datetime(string="Retrieved at", readonly=True)
    reported_month = fields.Char(readonly=True)
    as_of = fields.Date(string="Data imported on", readonly=True)
    status = fields.Selection([("estimated", "Estimated"), ("invoiced", "Invoiced")], readonly=True)
    used = fields.Integer(readonly=True)
    free = fields.Integer(readonly=True)
    paid = fields.Integer(string="Billed", readonly=True)
    remaining = fields.Integer(string="Free remaining", readonly=True)
    consumption_promotion = fields.Integer(string="Consumption promotion", readonly=True)
    compensation_promotion = fields.Integer(string="Compensation promotion", readonly=True)

    def action_refresh(self):
        self.ensure_one()
        self.backend_id._assert_admin()
        if not self.backend_id._may_send():
            raise UserError(_("Enable the Immoweb connection first."))
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", self.month):
            raise UserError(_("Enter the month as YYYY-MM."))
        try:
            data = ImmowebClient(self.backend_id).request("GET", "/consumption", service="visibility", params={
                "offererId": self.backend_id.offerer_id, "month": self.month,
            })
        except ImmowebError as exc:
            raise UserError(str(exc)) from None
        values = {key: data.get(key) for key in ("used", "free", "paid", "remaining")}
        values.update(consumption_promotion=data.get("consumptionPromotion"), compensation_promotion=data.get("compensationPromotion"))
        if any(type(value) is not int or value < 0 for value in values.values()) or data.get("status") not in ("estimated", "invoiced"):
            raise UserError(_("Immoweb returned an invalid consumption response."))
        self.write({**values, "as_of": data.get("asOf"), "status": data["status"], "checked_at": fields.Datetime.now(), "reported_month": self.month})
        return dict(self.get_record_default_action(), target="new")
