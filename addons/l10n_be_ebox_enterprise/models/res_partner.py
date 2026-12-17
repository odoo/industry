# Part of Odoo. See LICENSE file for full copyright and licensing details.

import logging
import re

import requests

from odoo import api, fields, models

from ..const import EBOX_PAGE_SIZE, EBOX_TIMEOUT

_logger = logging.getLogger(__name__)


class ResPartner(models.Model):
    _inherit = 'res.partner'

    official_document_cbe = fields.Char(
        string="CBE Number",
        compute='_compute_official_document_cbe',
        store=True,
        index='btree_not_null',
        help="Belgian Crossroads Bank for Enterprises (BCE/KBO) number used to fetch official documents.",
    )
    last_ebox_enterprise_sync_date = fields.Datetime(
        string="Last e-Box Sync",
        copy=False,
        readonly=True,
        help="Start time of the last successful e-Box Enterprise sync: the next sync only fetches messages received after it.",
    )
    ebox_enterprise_folder_id = fields.Many2one(
        'documents.document',
        string="e-Box Folder",
        domain=[('type', '=', 'folder')],
        copy=False,
        ondelete='set null',
        help="Folder where the documents fetched from this client's e-Box are stored. "
             "Created in Official Documents / e-Box Enterprise at the first sync if empty.",
    )
    ebox_enterprise_message_count = fields.Integer(compute='_compute_ebox_enterprise_message_count')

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

    def _compute_ebox_enterprise_message_count(self):
        counts = dict(self.env['l10n_be_ebox_enterprise.message']._read_group(
            [('partner_id', 'in', self.ids)], ['partner_id'], ['__count'],
        ))
        for partner in self:
            partner.ebox_enterprise_message_count = counts.get(partner._origin, 0)

    # -------------------------------------------------------------------------
    # ACTIONS
    # -------------------------------------------------------------------------

    def action_view_ebox_enterprise_messages(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': self.env._("e-Box Messages"),
            'res_model': 'l10n_be_ebox_enterprise.message',
            'view_mode': 'list,form',
            'domain': [('partner_id', '=', self.id)],
            'context': {'default_partner_id': self.id},
        }

    # -------------------------------------------------------------------------
    # SYNC LOGIC
    # -------------------------------------------------------------------------

    def _filter_ebox_enterprise_syncable(self):
        return self.filtered('official_document_cbe')

    def _sync_partner_documents(self):
        result = super()._sync_partner_documents()
        Message = self.env['l10n_be_ebox_enterprise.message']
        integration_result = {'status': 'not_processable', 'messages': Message}
        if not self._filter_ebox_enterprise_syncable():
            return {**result, 'ebox_enterprise': integration_result}
        sync_date = fields.Datetime.now()
        # 1. Capture the new messages: the sync date only moves forward once they are all stored,
        #    and the unique constraint prevents duplicates if a listing is fetched twice.
        try:
            with self.env.cr.savepoint():
                headers = self._ebox_enterprise_get_request_headers()
                self._ebox_enterprise_fetch_messages(headers)
                self.last_ebox_enterprise_sync_date = sync_date
        except Exception:
            _logger.exception("e-Box Enterprise: fetching the messages of partner %s failed", self.id)
            integration_result['status'] = 'failed'
            return {**result, 'ebox_enterprise': integration_result}
        # 2. Process each message on its own, the new ones and the ones that failed during a previous sync.
        to_process = Message.search(
            [('partner_id', '=', self.id), ('state', 'in', ('new', 'error'))],
            order='receipt_date, id',
        )
        integration_result['messages'] = to_process._process(headers)
        integration_result['status'] = 'failed' if to_process.filtered(lambda m: m.state == 'error') else 'success'
        return {**result, 'ebox_enterprise': integration_result}

    # -------------------------------------------------------------------------
    # E-BOX API
    # -------------------------------------------------------------------------

    def _ebox_enterprise_get_request_headers(self):
        self.ensure_one()
        return {
            'Authorization': f'Bearer {self.env.company._l10n_be_ebox_enterprise_get_access_token()}',
            'Accept': 'application/json',
            'On-Behalf-Of-Enterprise-Number': re.sub(r'\D', '', self.official_document_cbe or '').zfill(10),
        }

    def _ebox_enterprise_get_message_items(self, headers):
        """ List the e-Box messages of this client.

        Flow (https://dev.eboxenterprise.be/docs/dc/onboarding_process):
          1. Get an OAuth access token from the Social Security OAuth server.
          2. Ask the Document Provider Registry which Message Registries (Document Providers) exist.
             Do not hardcode the socsec one: there are several providers (e.g. SPF Economie).
          3. GET {registry}/ebox/messages on each provider, paginated.
             The client's e-Box is selected by the On-Behalf-Of-Enterprise-Number header, and requires
             an "e-Box Document Consumer" mandate validated by the client in Mahis.
        Listing messages doesn't mark them as read; downloading their main content does.
        Only the messages received after last_ebox_enterprise_sync_date are listed.

        :param headers: see _ebox_enterprise_get_request_headers
        :return: list of (registry_url, message) where message is a dict of the Message schema of the
                 e-Box REST API v3, and registry_url the Document Provider to call for its attachments.
        """
        self.ensure_one()
        params = {'pageSize': EBOX_PAGE_SIZE, 'folder': 'in'}
        if self.last_ebox_enterprise_sync_date:
            params['receivedAfter'] = self.last_ebox_enterprise_sync_date.strftime('%Y-%m-%dT%H:%M:%SZ')
        items = []
        for registry_url in self.env.company._l10n_be_ebox_enterprise_get_message_registry_urls(headers):
            page = 1
            while True:
                response = requests.get(
                    f'{registry_url}/ebox/messages',
                    headers=headers,
                    params={**params, 'page': page},
                    timeout=EBOX_TIMEOUT,
                )
                response.raise_for_status()
                data = response.json()
                items += [(registry_url, item) for item in data.get('items', [])]
                if not data.get('items') or page * EBOX_PAGE_SIZE >= data.get('totalItems', 0):
                    break
                page += 1
        return items

    def _ebox_enterprise_fetch_messages(self, headers):
        self.ensure_one()
        items = self._ebox_enterprise_get_message_items(headers)
        return self.env['l10n_be_ebox_enterprise.message']._create_from_ebox_items(self, items)

    # -------------------------------------------------------------------------
    # DOCUMENTS
    # -------------------------------------------------------------------------

    @api.model
    def _ebox_enterprise_get_folder(self):
        return self._official_document_get_folder(
            'l10n_be_ebox_enterprise.documents_folder_ebox_enterprise',
            {'name': self.env._("e-Box Enterprise"), 'folder_id': self._official_document_get_root_folder().id},
        )

    def _ebox_enterprise_get_client_folder(self):
        client = self.commercial_partner_id
        if not client.ebox_enterprise_folder_id.active:
            client.ebox_enterprise_folder_id = self.env['documents.document'].create({
                'type': 'folder',
                'name': client.name,
                'folder_id': self._ebox_enterprise_get_folder().id,
                'partner_id': client.id,
            })
        return client.ebox_enterprise_folder_id
