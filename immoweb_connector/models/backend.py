import os
import uuid

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from ..property_constants import PUBLICATION_DOMAIN
from ..utils import fingerprint


class ImmowebBackend(models.Model):
    _name = "immoweb.backend"
    _description = "Immoweb Connection"
    _check_company_auto = True

    name = fields.Char(required=True)
    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company, ondelete="restrict")
    enabled = fields.Boolean(string="Automatic publishing", default=False, copy=False)
    boost_enabled = fields.Boolean(string="Rocket Boost", copy=False)
    environment = fields.Selection([("test", "Immoweb TEST"), ("production", "Immoweb production")], required=True, default="test")
    api_key = fields.Char(groups="base.group_system", copy=False)
    auth_username = fields.Char(string="Immoweb PRO email", groups="base.group_system", copy=False)
    auth_password = fields.Char(string="Immoweb PRO password", groups="base.group_system", copy=False)
    access_token = fields.Text(groups="base.group_system", copy=False)
    refresh_token = fields.Text(groups="base.group_system", copy=False)
    offerer_id = fields.Char(string="Agency reference", help="The agency reference registered for your software by Immoweb. This is not necessarily the Immoweb customer ID.")
    source_system = fields.Char(required=True, default="Odoo", size=50)
    source_system_version = fields.Char(required=True, default="20.0", size=20)
    namespace = fields.Char(required=True, readonly=True, copy=False, default=lambda self: uuid.uuid4().hex[:16])
    identity_field = fields.Char(help="Optional existing stable listing reference. Set this to the reference already used by your previous Immoweb software when migrating; otherwise generated references are used.")
    automation_ids = fields.Many2many("base.automation", "immoweb_backend_automation_rel", string="Managed automations", copy=False)
    binding_ids = fields.One2many("immoweb.binding", "backend_id", string="Listings")
    scan_cursor = fields.Integer(default=0, copy=False)
    last_error = fields.Text(readonly=True, copy=False)

    _company_unique = models.Constraint("UNIQUE(company_id)", "Configure one Immoweb connection per company.")

    @api.constrains("identity_field", "enabled", "api_key", "offerer_id", "access_token", "refresh_token", "auth_username", "auth_password")
    def _check_configuration(self):
        for backend in self:
            if backend.identity_field:
                field = self.env["product.product"]._fields.get(backend.identity_field)
                if not field or field.type not in ("char", "integer"):
                    raise ValidationError(_("The listing identity field must be a text or integer field on the product."))
            if backend.enabled and (not backend.api_key or not backend.offerer_id):
                raise ValidationError(_("Set the API key and agency reference before enabling publishing."))
            if backend.enabled and not (backend.refresh_token or backend.access_token or (backend.auth_username and backend.auth_password)):
                raise ValidationError(_("Configure an Immoweb PRO login or a refresh token before enabling publishing."))
            if backend.offerer_id and len(backend.offerer_id) > 50:
                raise ValidationError(_("The agency reference must not exceed 50 characters."))

    def write(self, vals):
        vals = dict(vals)
        if any(any(key in vals and backend[key] != vals[key] for key in ("environment", "auth_username", "auth_password")) for backend in self):
            vals.setdefault("access_token", False)
            vals.setdefault("refresh_token", False)
        identity_keys = {"company_id", "environment", "identity_field", "namespace", "source_system", "offerer_id"}
        for backend in self:
            changed = [key for key in identity_keys.intersection(vals) if (backend[key].id if key == "company_id" else backend[key]) != vals[key]]
            if changed and backend.binding_ids:
                raise UserError(_("Listing identities and environment are fixed once listings are linked. Migrate the existing portfolio before changing them."))
            if (backend.enabled and vals.get("enabled") is False) or (backend.boost_enabled and vals.get("boost_enabled") is False):
                backend.binding_ids._lock_backend()
        result = super().write(vals)
        if vals.get("enabled") is False or vals.get("boost_enabled") is False:
            self.env["immoweb.boost"].sudo().search([
                ("binding_id.backend_id", "in", self.ids), ("state", "=", "queued"),
            ]).write({"state": "failed", "message": _("Cancelled because the connection or Rocket Boost was disabled.")})
        if "enabled" in vals:
            self._sync_automations()
        return result

    def unlink(self):
        if any(backend.binding_ids for backend in self):
            raise UserError(_("Keep the connection while it has linked listings. Turn off publication on the products to withdraw them before removing the connection."))
        self.automation_ids.unlink()
        return super().unlink()

    def _assert_admin(self):
        if not self.env.su and not self.env.user.has_group("base.group_system"):
            raise UserError(_("Only a Settings administrator can configure Immoweb."))
        self.check_access("write")

    def _source_domain(self):
        self.ensure_one()
        return [("company_id", "=", self.company_id.id)]

    def _source_model(self):
        self.ensure_one()
        return self.env["product.product"].sudo().with_company(self.company_id).with_context(active_test=False)

    def _may_send(self):
        self.ensure_one()
        if not self.enabled:
            return False
        if self.environment == "production":
            stage = os.environ.get("ODOO_STAGE")
            if stage and stage != "production":
                raise UserError(_("Immoweb production publishing is blocked outside the Odoo.sh production stage."))
            if self.env["ir.config_parameter"].sudo().get_bool("database.is_neutralized"):
                raise UserError(_("Immoweb production publishing is blocked in a neutralized database."))
        return True

    def _eligible(self, record):
        self.ensure_one()
        return bool(record.filtered_domain(self._source_domain() + PUBLICATION_DOMAIN))

    def _metadata(self, estate_id):
        return {"source": {
            "sourceSystem": self.source_system,
            "sourceSystemVersion": self.source_system_version,
            "offererId": self.offerer_id,
            "offererEstateId": estate_id,
        }}

    def _prepare_payload(self, binding):
        self.ensure_one()
        record = self._source_model().browse(binding.res_id).exists()
        if binding.source_deleted or not record or not self._eligible(record):
            return "deactivate", {"metaData": self._metadata(binding.offerer_estate_id)}
        payload = record._immoweb_payload(binding)
        payload["metaData"] = self._metadata(binding.offerer_estate_id)
        return "upsert", payload

    def _related_paths(self):
        """Native automations for records contributing to a property's payload."""
        return {
            "product_tmpl_id": "product.template",
            "product_tmpl_id.immoweb_image_ids": "immoweb.product.image",
            "immoweb_agent_id": "res.partner", "immoweb_country_id": "res.country",
            "immoweb_subtype_id": "immoweb.property.type", "taxes_id": "account.tax",
            "company_id": "res.company",
        }

    def _sync_automations(self):
        for backend in self.sudo():
            backend.automation_ids.unlink()
            if not backend.enabled:
                continue
            automations = self.env["base.automation"]
            paths = {"": "product.product", **backend._related_paths()}
            for relation, model_name in paths.items():
                model_id = self.env["ir.model"]._get_id(model_name)
                for trigger, deleted in [("on_create_or_write", False), ("on_unlink", True)]:
                    code = (
                        f"env['immoweb.backend'].sudo().browse({backend.id})"
                        f"._source_changed(records, relation={relation!r}, deleted={deleted!r})"
                    )
                    automation = self.env["base.automation"].sudo().create({
                        "name": f"Immoweb: {backend.name} / {relation or 'property'} / {trigger}",
                        "model_id": model_id,
                        "trigger": trigger,
                        "action_server_ids": [fields.Command.create({
                            "name": "Queue Immoweb synchronization",
                            "model_id": model_id,
                            "state": "code",
                            "code": code,
                            "usage": "base_automation",
                        })],
                    })
                    automations |= automation
            backend.automation_ids = automations

    def _source_changed(self, records, *, relation="", deleted=False):
        self.ensure_one()
        if not self.enabled or self.env.context.get("immoweb_no_enqueue"):
            return
        roots = self._source_model()
        if relation:
            roots = roots.search(self._source_domain() + [(relation, "in", records.ids)])
        else:
            if records._name != "product.product":
                return
            roots = roots.browse(records.ids)
        for record in roots:
            self._queue_record(record, deleted=deleted and not relation)

    def _queue_record(self, record, *, deleted=False):
        self.ensure_one()
        # Serialize binding creation, including changes coming from related records.
        self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [self.id, record.id])
        binding = self.env["immoweb.binding"].sudo().search([("backend_id", "=", self.id), ("res_id", "=", record.id)], limit=1)
        if not binding:
            if deleted or not self._eligible(record):
                return binding
            identity = str(record[self.identity_field]) if self.identity_field else f"{self.namespace}-{record.id}"
            if not identity or identity in ("False", "0") or len(identity) > 50:
                raise ValidationError(_("The property's Immoweb reference must be nonempty and at most 50 characters."))
            binding = self.env["immoweb.binding"].sudo().create({
                "backend_id": self.id, "res_id": record.id,
                "name": record.display_name, "offerer_estate_id": identity,
            })
        binding._queue(source_deleted=deleted)
        return binding

    def action_apply(self):
        self._assert_admin()
        self._check_configuration()
        for backend in self.sudo():
            backend.scan_cursor = 0
            backend.binding_ids._queue()
        self.env["immoweb.binding"]._trigger_dispatch()
        return {"type": "ir.actions.client", "tag": "display_notification", "params": {
            "title": _("Immoweb configuration saved"),
            "message": _("Existing links were queued. The scheduled reconciliation will discover matching properties."),
            "type": "success", "sticky": False,
        }}

    def action_open_bindings(self):
        self._assert_admin()
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id("immoweb_connector.action_immoweb_bindings")
        action.update(domain=[("backend_id", "=", self.id)], context={"default_backend_id": self.id})
        return action

    def action_open_boosts(self, periods=False):
        self._assert_admin()
        self.ensure_one()
        action_id = "action_immoweb_boost_periods" if periods else "action_immoweb_boosts"
        action = self.env["ir.actions.actions"]._for_xml_id("immoweb_connector." + action_id)
        return dict(action, domain=[("binding_id.backend_id", "=", self.id)])

    def action_boost_consumption(self):
        self._assert_admin()
        self.ensure_one()
        return {
            "type": "ir.actions.act_window", "name": _("Rocket Boost consumption"),
            "res_model": "immoweb.boost.consumption", "view_mode": "form", "target": "new",
            "context": {"default_backend_id": self.id},
        }

    @api.model
    def _cron_reconcile(self, limit=100):
        """Catch relation moves, missed hooks and pre-existing source records."""
        for backend in self.sudo().search([("enabled", "=", True)]):
            records = backend._source_model().search(backend._source_domain() + [("id", ">", backend.scan_cursor)], order="id", limit=limit)
            batch = self.env["immoweb.binding"].sudo().search([("backend_id", "=", backend.id), ("res_id", "in", records.ids)])
            by_product = {binding.res_id: binding for binding in batch}
            for record in records:
                binding = by_product.get(record.id)
                if not binding:
                    backend._queue_record(record)
                elif not binding.dirty:
                    try:
                        operation, payload = backend._prepare_payload(binding)
                        current_hash = fingerprint(operation, payload)
                    except (ValidationError, ValueError, TypeError, OverflowError):
                        # Invalid records remain visible in the sync monitor.
                        continue
                    previous_hash = binding.request_id.payload_hash or binding.synced_hash
                    if current_hash != previous_hash:
                        backend._queue_record(record)
            backend.scan_cursor = records[-1].id if len(records) == limit else 0
            # Deleted source records must also be withdrawn if a hook was unavailable.
            bindings = backend.binding_ids.filtered(lambda binding: not binding.source_deleted)
            sources = backend._source_model().browse(bindings.mapped("res_id")).exists()
            source_ids = set(sources.ids)
            owned_ids = set(sources.filtered_domain(backend._source_domain()).ids)
            for binding in bindings:
                if binding.res_id not in source_ids:
                    binding._queue(source_deleted=True)
                elif not binding.dirty and binding.last_operation != "deactivate" and binding.res_id not in owned_ids:
                    backend._queue_record(sources.browse(binding.res_id))
