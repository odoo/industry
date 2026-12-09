# Part of Odoo. See LICENSE file for full copyright and licensing details.

import logging
from enum import StrEnum

from odoo import api, fields, models

_logger = logging.getLogger(__name__)


class EboxEnterpriseDocumentType(StrEnum):
    DUMMY_ONE = 'dummy_one'
    DUMMY_TWO = 'dummy_two'
    DUMMY_THREE = 'dummy_three'


class ResPartner(models.Model):
    _inherit = 'res.partner'

    official_document_cbe = fields.Char(
        string="CBE Number",
        compute='_compute_official_document_cbe',
        store=True,
        index='btree_not_null',
        help="Belgian Crossroads Bank for Enterprises (BCE/KBO) number used to fetch official documents.",
    )

    @api.depends(
        'vat', 'country_id', 'additional_identifiers',
        'commercial_partner_id.vat', 'commercial_partner_id.country_id',
        'commercial_partner_id.additional_identifiers',
    )
    def _compute_official_document_cbe(self):
        for partner in self:
            partner.official_document_cbe = partner._get_official_document_cbe() if partner.is_company else ""

    def _get_official_document_cbe(self):
        self.ensure_one()
        return self._get_all_identifiers(enrich=True).get('BE_EN') or False

    # -------------------------------------------------------------------------
    # SYNC LOGIC
    # -------------------------------------------------------------------------

    def _filter_ebox_enterprise_syncable(self):
        return self.filtered('official_document_cbe')

    def _sync_partner_documents(self):
        result = super()._sync_partner_documents()
        integration_result = {'status': 'not_processable', 'messages': []}
        if not self._filter_ebox_enterprise_syncable():
            return {**result, 'ebox_enterprise': integration_result}
        try:
            with self.env.cr.savepoint():
                messages = self._ebox_enterprise_fetch_messages()
                self._ebox_enterprise_process_messages(messages)
                integration_result['status'] = 'success'
                integration_result['messages'] = messages
        except Exception:
            _logger.exception("Official documents sync failed for partner %s", self.id)
            integration_result['status'] = 'failed'
        return {**result, 'ebox_enterprise': integration_result}

    def _ebox_enterprise_fetch_messages(self):
        self.ensure_one()
        return []

    def _ebox_enterprise_process_messages(self, messages):
        self.ensure_one()
        document_methods = self._get_ebox_enterprise_document_type_handlers()
        for message in messages:
            method = document_methods.get(message.get('type'))
            if not method:
                _logger.warning("Unhandled official document type %r (partner %s)", message.get('type'), self.id)
                continue
            method(message)

    # -------------------------------------------------------------------------
    # DOCUMENT TYPE HANDLERS
    # -------------------------------------------------------------------------

    def _get_ebox_enterprise_document_type_handlers(self):
        return {
            EboxEnterpriseDocumentType.DUMMY_ONE: self._ebox_enterprise_handle_dummy_one,
            EboxEnterpriseDocumentType.DUMMY_TWO: self._ebox_enterprise_handle_dummy_two,
            EboxEnterpriseDocumentType.DUMMY_THREE: self._ebox_enterprise_handle_dummy_three,
        }

    def _ebox_enterprise_handle_dummy_one(self, message):
        self.ensure_one()

    def _ebox_enterprise_handle_dummy_two(self, message):
        self.ensure_one()

    def _ebox_enterprise_handle_dummy_three(self, message):
        self.ensure_one()
