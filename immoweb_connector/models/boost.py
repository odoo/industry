from datetime import datetime, timezone
from urllib.parse import quote

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..api_client import ImmowebClient, ImmowebError


def _period(data):
    """Normalize API timestamps to Odoo's UTC datetimes."""
    try:
        values = {}
        for key, source in (("start_at", "startDate"), ("end_at", "endDate")):
            value = datetime.fromisoformat(data[source])
            if not value.tzinfo:
                raise ValueError("Missing timezone")
            values[key] = value.astimezone(timezone.utc).replace(tzinfo=None)
        return values
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ImmowebError("Immoweb returned an invalid Boost period.") from None


class ImmowebBinding(models.Model):
    _inherit = "immoweb.binding"

    boost_eligible = fields.Boolean(readonly=True)
    boost_start = fields.Datetime(string="Boost starts", readonly=True)
    boost_end = fields.Datetime(string="Boost ends", readonly=True)
    boost_checked_at = fields.Datetime(string="Last checked", readonly=True)
    boost_message = fields.Text(string="Boost information", readonly=True)
    boost_environment = fields.Selection(related="backend_id.environment", string="Environment")
    boost_request_id = fields.Many2one("immoweb.boost", readonly=True, copy=False)
    boost_period_ids = fields.One2many("immoweb.boost.period", "binding_id", readonly=True)
    boost_state = fields.Selection([
        ("unknown", "Refresh required"), ("eligible", "Eligible"), ("unavailable", "Unavailable"),
        ("active", "Active"), ("queued", "Activation queued"), ("uncertain", "Activation outcome unknown"),
    ], compute="_compute_boost_state", string="Rocket Boost")

    @api.depends("boost_checked_at", "boost_eligible", "boost_end", "boost_request_id.state")
    def _compute_boost_state(self):
        for binding in self:
            state = binding.boost_request_id.state
            if state in ("queued", "sending", "uncertain"):
                binding.boost_state = "queued" if state == "queued" else "uncertain"
            elif binding.boost_end:
                binding.boost_state = "active" if binding.boost_end > fields.Datetime.now() else "unknown"
            else:
                binding.boost_state = ("eligible" if binding.boost_eligible else "unavailable") if binding.boost_checked_at else "unknown"

    def _check_boost_connection(self):
        self.ensure_one()
        if not self.backend_id.boost_enabled or not self.backend_id._may_send():
            raise UserError(_("Enable the Immoweb connection and Rocket Boost in Settings first."))
        if not self.classified_id:
            raise UserError(_("Wait for Immoweb to publish the listing and return its classified UUID."))

    def _refresh_boost_status(self, client=None):
        for backend in self.backend_id:
            bindings = self.filtered(lambda binding: binding.backend_id == backend)
            for binding in bindings:
                binding._check_boost_connection()
            connection = client or ImmowebClient(backend)
            for offset in range(0, len(bindings), 10):
                batch = bindings[offset:offset + 10]
                data = connection.request("GET", "/classifieds/boost-statuses", service="visibility", params={
                    "classifiedIds": ",".join(batch.mapped("classified_id")),
                })
                if not isinstance(data.get("results"), list):
                    raise ImmowebError("Immoweb returned an invalid Boost status response.")
                results = {item["classifiedId"]: item for item in data["results"] if isinstance(item, dict) and "classifiedId" in item}
                for binding in batch:
                    result = results.get(binding.classified_id, {})
                    eligibility = result.get("eligibility", {})
                    values = {"boost_checked_at": fields.Datetime.now(), "boost_start": False, "boost_end": False}
                    if result.get("activeBoost"):
                        period = _period(result["activeBoost"])
                        values.update(boost_eligible=False, boost_start=period["start_at"], boost_end=period["end_at"], boost_message=False)
                    elif isinstance(eligibility, dict) and isinstance(eligibility.get("eligible"), bool):
                        values.update(boost_eligible=eligibility["eligible"], boost_message=eligibility.get("message") or False)
                    else:
                        raise ImmowebError("Immoweb did not return a Boost status for this listing.")
                    binding.write(values)

    def _refresh_boost_history(self, client):
        self.ensure_one()
        data = client.request("GET", f"/classifieds/{quote(self.classified_id, safe='')}/boosts", service="visibility")
        if "currentBoost" not in data or not isinstance(data.get("previousBoosts"), list):
            raise ImmowebError("Immoweb returned an invalid Boost history.")
        periods = ([data["currentBoost"]] if data["currentBoost"] else []) + data["previousBoosts"]
        self.write({"boost_period_ids": [fields.Command.clear()] + [fields.Command.create(_period(item)) for item in periods]})
        return data

    def action_refresh_boost(self):
        self.ensure_one()
        self.backend_id._assert_admin()
        self._check_boost_connection()
        client = ImmowebClient(self.backend_id)
        try:
            self.sudo()._refresh_boost_status(client)
            history = self.sudo()._refresh_boost_history(client)
            if self.boost_request_id.state == "uncertain":
                self.boost_request_id.sudo()._reconcile(history)
        except ImmowebError as exc:
            raise UserError(str(exc)) from None
        return True

    def action_open_boost_activation(self):
        self.action_refresh_boost()
        return {
            "type": "ir.actions.act_window", "name": _("Activate Rocket Boost"),
            "res_model": self._name, "res_id": self.id, "view_mode": "form", "target": "new",
            "views": [(self.env.ref("immoweb_connector.view_immoweb_boost_activation").id, "form")],
        }

    def action_activate_boost(self):
        self.ensure_one()
        self.backend_id._assert_admin()
        self._lock_backend()
        self._check_boost_connection()
        if self.boost_request_id.state in ("queued", "sending", "uncertain"):
            raise UserError(_("Resolve the previous activation before purchasing another Boost."))
        purchase = self.env["immoweb.boost"].sudo().create({
            "binding_id": self.id, "classified_id": self.classified_id, "requested_by": self.env.uid,
        })
        self.sudo().boost_request_id = purchase
        self._trigger_dispatch()
        return {"type": "ir.actions.act_window_close"}


class ImmowebBoost(models.Model):
    _name = "immoweb.boost"
    _description = "Immoweb Rocket Boost Purchase"
    _order = "id desc"
    _rec_name = "binding_id"

    binding_id = fields.Many2one("immoweb.binding", required=True, readonly=True, ondelete="restrict", index=True)
    company_id = fields.Many2one(related="binding_id.company_id", store=True, index=True)
    classified_id = fields.Char(required=True, readonly=True)
    requested_by = fields.Many2one("res.users", required=True, readonly=True, ondelete="restrict")
    state = fields.Selection([
        ("queued", "Queued"), ("sending", "Submitting"), ("done", "Activated"),
        ("uncertain", "Outcome unknown"), ("failed", "Not activated"), ("reviewed", "Confirmed not purchased"),
    ], default="queued", required=True, readonly=True, index=True)
    boost_id = fields.Char(string="Immoweb purchase reference", readonly=True)
    submitted_at = fields.Datetime(readonly=True)
    message = fields.Text(string="Result", readonly=True)
    period_ids = fields.One2many(related="binding_id.boost_period_ids", readonly=True)

    _one_pending = models.UniqueIndex(
        "(binding_id) WHERE state IN ('queued', 'sending', 'uncertain')",
        "Resolve the existing Rocket Boost activation before purchasing again.",
    )

    def _process(self, client):
        self.ensure_one()
        binding = self.binding_id
        if self.state == "sending":
            # The worker may have died after sending the PUT. Never send it again.
            self.state = "uncertain"
            try:
                self._reconcile(binding._refresh_boost_history(client))
            except ImmowebError as exc:
                self.message = str(exc)
            return
        try:
            binding._check_boost_connection()
            product = binding.backend_id._source_model().browse(binding.res_id).exists()
            if binding.classified_id != self.classified_id or binding.source_deleted or not product or not binding.backend_id._eligible(product) or binding.remote_state != "ACTIVE":
                raise UserError(_("The property must still be published by this connection before activating a Boost."))
            binding._refresh_boost_status(client)
            if not binding.boost_eligible:
                raise UserError(binding.boost_message or _("This listing is not eligible or already has an active Boost."))
        except (ImmowebError, UserError) as exc:
            self.write({"state": "failed", "message": str(exc)})
            binding.boost_message = str(exc)
            return
        self.write({"state": "sending", "submitted_at": fields.Datetime.now()})
        # A purchase is durable before the non-idempotent request leaves Odoo.
        self.env.cr.commit()
        try:
            data = client.request("PUT", f"/classifieds/{quote(self.classified_id, safe='')}", service="visibility")
            if not isinstance(data.get("boostId"), str) or not data["boostId"]:
                raise ImmowebError("Immoweb did not return a purchase reference. Check the activation before purchasing again.", uncertain=True)
        except ImmowebError as exc:
            self.write({"state": "uncertain" if exc.uncertain else "failed", "message": str(exc)})
            binding.boost_message = str(exc)
            return
        self.write({"state": "done", "boost_id": data["boostId"], "message": False})
        self.env.cr.commit()
        try:
            binding._refresh_boost_status(client)
            binding._refresh_boost_history(client)
        except ImmowebError as exc:
            binding.boost_message = str(exc)

    def _reconcile(self, history):
        self.ensure_one()
        if history.get("currentBoost"):
            self.write({"state": "done", "message": _("An active Boost was observed at Immoweb. The purchase reference was not recovered; contact Immoweb for billing details.")})
        else:
            self.message = _("No active Boost was found. Review the previous periods and confirm the purchase outcome with Immoweb. An expired Boost may still have been billed.")

    def action_refresh(self):
        self.ensure_one()
        return self.binding_id.action_refresh_boost()

    def action_confirm_not_purchased(self):
        self.ensure_one()
        self.binding_id.backend_id._assert_admin()
        self.binding_id._lock_backend()
        if self.state != "uncertain":
            raise UserError(_("Only an activation with an unknown outcome can be reconciled manually."))
        self.sudo().write({"state": "reviewed", "message": _("An administrator confirmed with Immoweb that this purchase did not occur.")})
        return True


class ImmowebBoostPeriod(models.Model):
    _name = "immoweb.boost.period"
    _description = "Immoweb Boost Period"
    _order = "start_at desc"
    _rec_name = "start_at"

    binding_id = fields.Many2one("immoweb.binding", required=True, ondelete="cascade", index=True)
    company_id = fields.Many2one(related="binding_id.company_id", store=True, index=True)
    start_at = fields.Datetime(required=True, readonly=True)
    end_at = fields.Datetime(required=True, readonly=True)
