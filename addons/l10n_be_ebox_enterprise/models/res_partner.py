# Part of Odoo. See LICENSE file for full copyright and licensing details.

import logging
import re
import secrets
from datetime import UTC, datetime, timedelta

import jwt
import requests
from cryptography.hazmat.primitives import serialization

from odoo import api, fields, models
from odoo.exceptions import RedirectWarning, UserError

_logger = logging.getLogger(__name__)

EBOX_TIMEOUT = 20
EBOX_PAGE_SIZE = 100  # API max

# Social Security OAuth v5 (private_key_jwt client assertion, signed with the ChaMan X.509 certificate key).
EBOX_TOKEN_URL = "https://services.socialsecurity.be/REST/oauth/v5/token"
EBOX_PROVIDER_REGISTRY_URL = {
    'sim': "https://services-sim.socialsecurity.be/REST/ebox/enterprise/federation/documentProviderRegistry/v1/messageRegistries",
    'prod': "https://services.socialsecurity.be/REST/ebox/enterprise/federation/documentProviderRegistry/v1/messageRegistries",
}
EBOX_SCOPE = 'scope:document:management:ws-eboxrestentreprise:eboxrepresentativeconsultation'


def _ebox_date(value):
    return fields.Date.to_date(value[:10]) if value else None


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
        integration_result = {'status': 'not_processable', 'messages': self.env['l10n_be_ebox_enterprise.message']}
        if not self._filter_ebox_enterprise_syncable():
            return {**result, 'ebox_enterprise': integration_result}
        try:
            with self.env.cr.savepoint():
                sync_date = fields.Datetime.now()
                headers = self._ebox_enterprise_get_request_headers()
                messages = self._ebox_enterprise_fetch_messages(headers)
                messages._process(headers)
                integration_result['messages'] = messages
                self.last_ebox_enterprise_sync_date = sync_date
                integration_result['status'] = 'success'
        except Exception:
            _logger.exception("Official documents sync failed for partner %s", self.id)
            integration_result['status'] = 'failed'
        return {**result, 'ebox_enterprise': integration_result}

    # -------------------------------------------------------------------------
    # E-BOX API
    # -------------------------------------------------------------------------

    def _ebox_enterprise_get_config(self):
        company = self.env.company.sudo()
        certificate = company.l10n_be_ebox_enterprise_certificate_id
        if not company.l10n_be_ebox_enterprise_client_id or not certificate:
            raise RedirectWarning(
                self.env._("e-Box Enterprise is not configured: set its client ID and certificate in the Contacts settings."),
                self.env.ref('l10n_be_ebox_enterprise.action_contacts_settings').id,
                self.env._("Go to Settings"),
            )
        key = certificate.private_key_id
        if not key or key.public or key.loading_error:
            raise UserError(self.env._("The e-Box Enterprise certificate %s has no usable private key.", certificate.display_name))
        return {
            'mode': company.l10n_be_ebox_enterprise_mode,
            'client_id': company.l10n_be_ebox_enterprise_client_id,
            'private_key': serialization.load_pem_private_key(
                key.pem_key.content,
                key.password.encode() if key.password else None,
            ),
        }

    def _ebox_enterprise_get_access_token(self):
        config = self._ebox_enterprise_get_config()
        now = datetime.now(UTC)
        assertion = jwt.encode(
            {
                'iss': config['client_id'],
                'sub': config['client_id'],
                'aud': EBOX_TOKEN_URL,
                'iat': int(now.timestamp()),
                'exp': int((now + timedelta(minutes=1)).timestamp()),
                'jti': secrets.token_hex(16),
            },
            config['private_key'],
            algorithm='RS256',
        )
        response = requests.post(
            EBOX_TOKEN_URL,
            data={
                'grant_type': 'client_credentials',
                'client_assertion_type': 'urn:ietf:params:oauth:client-assertion-type:jwt-bearer',
                'client_assertion': assertion,
                'scope': EBOX_SCOPE,
            },
            timeout=EBOX_TIMEOUT,
        )
        response.raise_for_status()
        return response.json()['access_token']

    def _ebox_enterprise_get_request_headers(self):
        self.ensure_one()
        return {
            'Authorization': f'Bearer {self._ebox_enterprise_get_access_token()}',
            'Accept': 'application/json',
            'On-Behalf-Of-Enterprise-Number': re.sub(r'\D', '', self.official_document_cbe or '').zfill(10),
        }

    def _ebox_enterprise_get_message_registry_urls(self, headers):
        response = requests.get(
            EBOX_PROVIDER_REGISTRY_URL[self._ebox_enterprise_get_config()['mode']],
            headers={'Authorization': headers['Authorization'], 'Accept': 'application/json'},
            timeout=EBOX_TIMEOUT,
        )
        response.raise_for_status()
        today = fields.Date.today().isoformat()
        return [
            endpoint['url'].rstrip('/')
            for registry in response.json().get('items', [])
            for endpoint in registry.get('endpoints', [])
            if str(endpoint.get('apiVersion', '')).startswith('3')
            and not endpoint.get('isTemporarilyDeactivated')
            and endpoint.get('activationDate', today) <= today
            and endpoint.get('deactivationDate', '9999') > today
        ]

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
        for registry_url in self._ebox_enterprise_get_message_registry_urls(headers):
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
        """ Capture the e-Box messages of this client that are not in Odoo yet.

        :param headers: see _ebox_enterprise_get_request_headers
        :return: the new l10n_be_ebox_enterprise.message records, to process
        """
        self.ensure_one()
        items = self._ebox_enterprise_get_message_items(headers)
        Message = self.env['l10n_be_ebox_enterprise.message']
        captured_ids = set(Message.search([
            ('partner_id', '=', self.id),
            ('ebox_message_id', 'in', [item['messageId'] for _registry_url, item in items]),
        ]).mapped('ebox_message_id'))
        return Message.create([{
            'partner_id': self.id,
            'ebox_message_id': item['messageId'],
            'registry_url': registry_url,
            'message_type_id': item.get('messageTypeId'),
            'subject': self._ebox_enterprise_localized(item.get('subject')),
            'receipt_date': _ebox_date(item.get('receiptDate')) or fields.Date.context_today(self),
            'payload': item,
        } for registry_url, item in items if item['messageId'] not in captured_ids])

    def _ebox_enterprise_get_sender_name(self, registry_url, sender_enterprise_number, headers):
        if not sender_enterprise_number:
            return ""
        response = requests.get(
            f'{registry_url}/refData/senderOrganizations/{sender_enterprise_number}',
            headers=headers,
            timeout=EBOX_TIMEOUT,
        )
        if not response.ok:
            _logger.warning("e-Box sender organization %s not found (%s)", sender_enterprise_number, response.status_code)
            return sender_enterprise_number
        # Fixed language, not the client's: the name is matched against EBOX_CLASSIFICATION_RULES senders
        # (FR/NL names) and used as a document tag, so it must be the same for every client.
        return self._ebox_enterprise_localized(response.json().get('name'), lang='fr') or sender_enterprise_number

    def _ebox_enterprise_localized(self, localized, lang=None):
        localized = localized or {}
        lang = lang or (self.lang or self.env.lang or 'fr')[:2]
        return localized.get(lang) or localized.get('fr') or localized.get('nl') or localized.get('de') or ""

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
