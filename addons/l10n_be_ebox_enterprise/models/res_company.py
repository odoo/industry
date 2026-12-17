# Part of Odoo. See LICENSE file for full copyright and licensing details.

import secrets
from datetime import UTC, datetime, timedelta

import jwt
import requests
from cryptography.hazmat.primitives import serialization

from odoo import fields, models
from odoo.exceptions import RedirectWarning, UserError

from ..const import (
    EBOX_PROVIDER_REGISTRY_URL,
    EBOX_SCOPE,
    EBOX_TIMEOUT,
    EBOX_TOKEN_SAFETY_MARGIN,
    EBOX_TOKEN_URL,
)

# Access tokens per worker process: (dbname, mode, client ID, certificate ID) -> (token, expiration as UTC datetime).
# Kept in memory, not in the database: concurrent syncs would otherwise all write the same company row.
_ebox_token_cache = {}


class ResCompany(models.Model):
    _inherit = 'res.company'

    l10n_be_ebox_enterprise_mode = fields.Selection(
        selection=[
            ('sim', "Simulation"),
            ('prod', "Production"),
        ],
        string="e-Box Environment",
        default='sim',
        required=True,
    )
    l10n_be_ebox_enterprise_client_id = fields.Char(
        string="e-Box OAuth Client ID",
        groups='base.group_system',
    )
    l10n_be_ebox_enterprise_certificate_id = fields.Many2one(
        comodel_name='certificate.certificate',
        string="e-Box Certificate",
        domain="[('company_id', '=', id), ('private_key_id', '!=', False)]",
        groups='base.group_system',
    )

    # -------------------------------------------------------------------------
    # E-BOX API
    # -------------------------------------------------------------------------

    def _l10n_be_ebox_enterprise_get_config(self):
        """ :return: {mode, client_id, certificate_id}, plain values: no sudo record leaves this method
        :raise RedirectWarning: when e-Box Enterprise is not configured
        :raise UserError: when the certificate has no usable private key
        """
        self.ensure_one()
        # sudo: the client ID and certificate are admin-only, but every user syncing needs to check the config
        company = self.sudo()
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
            'certificate_id': certificate.id,
        }

    def _l10n_be_ebox_enterprise_get_access_token(self):
        """ :return: a valid access token, from the cache of this worker if possible """
        config = self._l10n_be_ebox_enterprise_get_config()
        key = (self.env.cr.dbname, config['mode'], config['client_id'], config['certificate_id'])
        now = datetime.now(UTC)
        token, expiration = _ebox_token_cache.get(key, (None, None))
        if token and now + EBOX_TOKEN_SAFETY_MARGIN < expiration:
            return token
        token, expires_in = self._l10n_be_ebox_enterprise_request_access_token(config)
        _ebox_token_cache[key] = (token, now + timedelta(seconds=expires_in))
        return token

    def _l10n_be_ebox_enterprise_request_access_token(self, config):
        """ Request a new access token from the OAuth server, bypassing the cache.
             :return: (access token, validity in seconds)
        """
        key = self.env['certificate.certificate'].sudo().browse(config['certificate_id']).private_key_id
        private_key = serialization.load_pem_private_key(
            key.pem_key.content,
            key.password.encode() if key.password else None,
        )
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
            private_key,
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
        data = response.json()
        return data['access_token'], int(data.get('expires_in') or 0)

    def _l10n_be_ebox_enterprise_get_message_registry_urls(self, headers):
        """ Ask the Document Provider Registry which Message Registries (Document Providers) are active.
        :return: the base URLs of the active e-Box REST API v3 Message Registries
        """
        self.ensure_one()
        response = requests.get(
            EBOX_PROVIDER_REGISTRY_URL[self.l10n_be_ebox_enterprise_mode],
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
