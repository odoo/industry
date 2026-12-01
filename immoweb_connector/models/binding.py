import json
import logging
from datetime import timedelta
from urllib.parse import quote

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from ..api_client import ImmowebClient, ImmowebError
from ..utils import fingerprint

_logger = logging.getLogger(__name__)
_LOCK_NAMESPACE = 1229802831


class ImmowebBinding(models.Model):
    _name = "immoweb.binding"
    _description = "Immoweb Listing Synchronization"
    _order = "write_date desc, id desc"
    _check_company_auto = True

    name = fields.Char(required=True, readonly=True)
    backend_id = fields.Many2one("immoweb.backend", required=True, ondelete="restrict", readonly=True)
    company_id = fields.Many2one(related="backend_id.company_id", store=True, index=True)
    res_id = fields.Integer(string="Odoo record ID", required=True, index=True, readonly=True)
    offerer_estate_id = fields.Char(string="Stable listing reference", required=True, readonly=True)
    source_deleted = fields.Boolean(readonly=True)
    revision = fields.Integer(default=0, readonly=True)
    dirty = fields.Boolean(default=True, index=True, readonly=True)
    next_attempt = fields.Datetime(index=True, readonly=True, default=fields.Datetime.now)
    failure_count = fields.Integer(readonly=True)
    request_id = fields.Many2one("immoweb.request", string="Latest request", readonly=True, ondelete="set null")
    request_ids = fields.One2many("immoweb.request", "binding_id", string="Request history", readonly=True)
    synced_at = fields.Datetime(readonly=True)
    synced_hash = fields.Char(readonly=True)
    last_operation = fields.Selection([("upsert", "Publish / update"), ("deactivate", "Withdraw")], readonly=True)
    last_error = fields.Text(readonly=True)
    classified_id = fields.Char(readonly=True)
    legacy_id = fields.Char(string="Immoweb listing ID", readonly=True)
    remote_state = fields.Char(readonly=True)
    listing_url = fields.Char(compute="_compute_listing_url")
    state = fields.Selection([
        ("queued", "Queued"), ("waiting", "Processing at Immoweb"),
        ("synced", "Published"), ("withdrawn", "Withdrawn"),
        ("error", "Needs attention"), ("uncertain", "Request outcome unknown"),
    ], compute="_compute_state")

    _source_unique = models.Constraint("UNIQUE(backend_id, res_id)", "An Odoo property can only have one link per Immoweb connection.")
    _identity_unique = models.Constraint("UNIQUE(backend_id, offerer_estate_id)", "The Immoweb listing reference must be unique per connection.")

    @api.depends("legacy_id")
    def _compute_listing_url(self):
        for binding in self:
            binding.listing_url = f"https://www.immoweb.be/en/classified/{binding.legacy_id}" if binding.legacy_id else False

    @api.depends("request_id.state", "last_error", "dirty", "last_operation", "synced_at")
    def _compute_state(self):
        for binding in self:
            current = binding.request_id.state
            if current in ("uncertain", "prepared"):
                binding.state = "uncertain"
            elif current == "submitted":
                binding.state = "waiting"
            elif binding.last_error:
                binding.state = "error"
            elif binding.dirty:
                binding.state = "queued"
            elif binding.last_operation == "deactivate":
                binding.state = "withdrawn"
            else:
                binding.state = "synced" if binding.synced_at else "queued"

    @api.model
    def _trigger_dispatch(self):
        # Native cron triggers are durable and notify workers only after commit.
        pending = self.env.cr.postcommit.data.setdefault("immoweb_connector.dispatch", set())
        if not pending:
            pending.add(True)
            self.env.ref("immoweb_connector.cron_immoweb_dispatch")._trigger()

    def _queue(self, *, force=False, **values):
        for binding in self:
            update = {
                "revision": binding.revision + 1, "dirty": True,
                "next_attempt": fields.Datetime.now(), "last_error": False, **values,
            }
            if force or binding.request_id.state in ("error", "rejected"):
                update["request_id"] = False
            if force:
                update["failure_count"] = 0
            binding.write(update)
        if self:
            self._trigger_dispatch()

    def _record_failure(self, message):
        self.ensure_one()
        count = self.failure_count + 1
        self.write({
            "failure_count": count, "last_error": message,
            "next_attempt": fields.Datetime.now() + timedelta(seconds=min(60 * 2 ** min(count - 1, 6), 3600)),
        })
        return count

    def _fail(self, message, *, retryable=False, uncertain=False, details=None):
        count = self._record_failure(message)
        if self.request_id:
            self.request_id.write({
                "state": "uncertain" if uncertain else "error",
                "error": message, "retryable": retryable and count < 8,
                "status_response": details or {},
            })

    def _process_one(self, client):
        self.ensure_one()
        current = self.request_id
        if current.state == "prepared":
            self._fail(_("The worker stopped after preparing a request. Its outcome must be reconciled before resending."), uncertain=True)
            return
        if current.state == "uncertain":
            return
        if current.state == "submitted":
            if not self._poll(client):
                return
            # Poll completion is durable before submitting the next revision.
            self.env.cr.commit()
        elif current.state in ("error", "rejected"):
            if not current.retryable and current.revision >= self.revision:
                return
        if not self.dirty:
            return
        try:
            operation, payload = self.backend_id._prepare_payload(self)
            digest = fingerprint(operation, payload)
        except (ValidationError, ValueError, TypeError, OverflowError) as exc:
            message = str(exc) if isinstance(exc, ValidationError) else _("A property field has an incompatible value or payload shape.")
            # Do not attach a local property error to an older completed request.
            self.write({"last_error": message, "dirty": False})
            return
        if digest == self.synced_hash:
            self.write({"dirty": False, "last_error": False, "failure_count": 0})
            return
        if operation == "deactivate" and not self.request_ids:
            self.write({"dirty": False, "last_operation": "deactivate", "synced_hash": digest, "last_error": False})
            return
        request_record = self.env["immoweb.request"].create({
            "binding_id": self.id, "operation": operation,
            "revision": self.revision, "payload": payload,
            "payload_hash": digest, "state": "prepared",
        })
        self.write({"request_id": request_record.id, "last_error": False})
        # A crash after this commit is explicitly marked uncertain on recovery.
        self.env.cr.commit()
        try:
            data = client.request("POST", "/upsert" if operation == "upsert" else "/deactivate", payload)
            reference = data.get("referenceId")
            if not isinstance(reference, str) or not reference:
                raise ImmowebError("Immoweb accepted the request without returning a referenceId.", uncertain=True)
        except ImmowebError as exc:
            self._fail(str(exc), retryable=exc.retryable, uncertain=exc.uncertain, details=exc.details)
            return
        request_record.write({"reference_id": reference, "state": "submitted", "submitted_at": fields.Datetime.now()})
        self.write({"next_attempt": fields.Datetime.now() + timedelta(seconds=30), "failure_count": 0})
        self.env.cr.commit()
        # One immediate status read often completes the request without a cron wait.
        self._poll(client)

    def _poll(self, client):
        self.ensure_one()
        current = self.request_id
        try:
            status = client.request("GET", f"/{quote(current.reference_id, safe='')}/status")
        except ImmowebError as exc:
            # A failed status read must never cause another POST of this revision.
            self._record_failure(str(exc))
            return False
        current.write({"status_response": status, "remote_status": status.get("status")})
        state = status.get("classifiedState") or {}
        remote_values = {}
        if state.get("classifiedId"):
            remote_values["classified_id"] = state["classifiedId"]
        if state.get("legacyId"):
            remote_values["legacy_id"] = str(state["legacyId"])
        if state.get("status"):
            remote_values["remote_state"] = state["status"]
        self.write(remote_values)
        if status.get("status") == "REJECTED":
            current.write({"state": "rejected", "error": json.dumps(status.get("errors", []), ensure_ascii=False), "retryable": False})
            self.write({"last_error": _("Immoweb rejected this change. See the request's status response for the affected fields."), "next_attempt": False})
            return False
        if status.get("status") != "PROCESSED":
            self.write({"last_error": False, "next_attempt": fields.Datetime.now() + timedelta(seconds=30)})
            return False
        current.write({"state": "done", "completed_at": fields.Datetime.now(), "error": False})
        expected_state = "ACTIVE" if current.operation == "upsert" else "INACTIVE"
        if state.get("status") and state["status"] != expected_state:
            self.write({"dirty": False, "last_error": _("Immoweb processed the request, but the listing is not in the requested publication state. Review the Immoweb result."), "next_attempt": False})
            return False
        self.write({
            "synced_at": fields.Datetime.now(), "synced_hash": current.payload_hash,
            "last_operation": current.operation, "last_error": False, "failure_count": 0,
            "dirty": self.revision != current.revision,
            "next_attempt": fields.Datetime.now() if self.revision != current.revision else False,
        })
        return True

    def _lock_backend(self):
        for backend in self.backend_id:
            # Serialize user actions with the worker, including across its commits.
            self.env.cr.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", [_LOCK_NAMESPACE, backend.id])
            if not self.env.cr.fetchone()[0]:
                raise UserError(_("Immoweb synchronization is currently running. Retry after the current request finishes."))

    def action_retry(self):
        self.backend_id._assert_admin()
        self._lock_backend()
        for binding in self.sudo():
            if binding.request_id.state == "submitted":
                binding.write({"next_attempt": fields.Datetime.now(), "last_error": False})
            else:
                binding._queue(force=True)
        self._trigger_dispatch()
        return True

    def action_open_source(self):
        self.backend_id._assert_admin()
        self.ensure_one()
        product = self.env["product.product"].browse(self.res_id).exists()
        if not product:
            raise UserError(_("The Odoo property was deleted."))
        return product.product_tmpl_id.get_record_default_action()

    @api.model
    def _cron_dispatch(self, limit=10):
        """Process durable requests with Odoo's cron locking and time budget."""
        backends = self.env["immoweb.backend"].sudo().browse()
        for backend in backends.search([("enabled", "=", True)]):
            try:
                if backend._may_send():
                    backends |= backend
            except UserError as exc:
                backend.last_error = str(exc)
        due = [
            ("backend_id", "in", backends.ids),
            "|", ("request_id.state", "in", ["prepared", "submitted"]),
            "&", ("dirty", "=", True),
            "|", ("request_id", "=", False),
            "|", ("request_id.state", "=", "done"),
            "&", ("request_id.state", "=", "error"), ("request_id.retryable", "=", True),
            "|", ("next_attempt", "=", False), ("next_attempt", "<=", fields.Datetime.now()),
        ]
        queue = self.sudo().with_context(immoweb_no_enqueue=True)
        purchases = self.env["immoweb.boost"].sudo()
        boost_domain = [("binding_id.backend_id", "in", backends.filtered("boost_enabled").ids), ("state", "in", ["queued", "sending"])]
        cron = self.env["ir.cron"]
        if not cron._commit_progress(remaining=queue.search_count(due) + purchases.search_count(boost_domain)):
            return
        for backend in backends:
            # This session lock also protects manual retries across POST commits.
            self.env.cr.execute("SELECT pg_try_advisory_lock(%s, %s)", [_LOCK_NAMESPACE, backend.id])
            if not self.env.cr.fetchone()[0]:
                continue
            try:
                backend.last_error = False
                client = ImmowebClient(backend)
                for purchase in purchases.search(boost_domain + [("binding_id.backend_id", "=", backend.id)], order="id", limit=limit):
                    try:
                        purchase._process(client)
                    except Exception as exc:
                        self.env.cr.rollback()
                        purchase.invalidate_recordset()
                        _logger.error("Immoweb Boost worker failed for purchase %s (%s).", purchase.id, type(exc).__name__)
                        state = purchase.state
                        if state != "done":
                            state = "uncertain" if state == "sending" else "failed"
                        purchase.write({
                            "state": state,
                            "message": _("The worker stopped unexpectedly. Check the activation with Immoweb before purchasing again."),
                        })
                    if not cron._commit_progress(1):
                        return
                for binding in queue.search(due + [("backend_id", "=", backend.id)], order="next_attempt, id", limit=limit):
                    try:
                        binding._process_one(client)
                    except Exception as exc:
                        self.env.cr.rollback()
                        _logger.error("Immoweb worker failed for binding %s (%s).", binding.id, type(exc).__name__)
                        binding.write({
                            "last_error": _("The synchronization worker stopped unexpectedly. Review the request history before retrying."),
                            "next_attempt": fields.Datetime.now() + timedelta(minutes=5),
                        })
                    if not cron._commit_progress(1):
                        return
            finally:
                self.env.cr.rollback()
                self.env.cr.execute("SELECT pg_advisory_unlock(%s, %s)", [_LOCK_NAMESPACE, backend.id])
                self.env.cr.commit()


class ImmowebRequest(models.Model):
    _name = "immoweb.request"
    _description = "Immoweb Request History"
    _order = "id desc"
    _rec_name = "reference_id"

    binding_id = fields.Many2one("immoweb.binding", required=True, ondelete="cascade", readonly=True, index=True)
    company_id = fields.Many2one(related="binding_id.company_id", store=True, index=True)
    operation = fields.Selection([("upsert", "Publish / update"), ("deactivate", "Withdraw")], required=True, readonly=True)
    revision = fields.Integer(required=True, readonly=True)
    payload = fields.Json(readonly=True)
    payload_hash = fields.Char(readonly=True)
    state = fields.Selection([
        ("prepared", "Prepared"), ("submitted", "Processing at Immoweb"), ("done", "Processed"),
        ("rejected", "Rejected"), ("error", "Failed"), ("uncertain", "Outcome unknown"),
    ], required=True, default="prepared", readonly=True)
    reference_id = fields.Char(readonly=True)
    remote_status = fields.Char(readonly=True)
    status_response = fields.Json(readonly=True)
    error = fields.Text(readonly=True)
    retryable = fields.Boolean(readonly=True)
    submitted_at = fields.Datetime(readonly=True)
    completed_at = fields.Datetime(readonly=True)
    payload_text = fields.Text(compute="_compute_json_text")
    status_text = fields.Text(compute="_compute_json_text")

    @api.depends("payload", "status_response")
    def _compute_json_text(self):
        for record in self:
            record.payload_text = json.dumps(record.payload or {}, ensure_ascii=False, indent=2)
            record.status_text = json.dumps(record.status_response or {}, ensure_ascii=False, indent=2)
