# Part of Odoo. See LICENSE file for full copyright and licensing details.

import logging

import requests

from odoo import fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    l10n_be_ebox_enterprise_mode = fields.Selection(
        related='company_id.l10n_be_ebox_enterprise_mode', readonly=False)
    l10n_be_ebox_enterprise_client_id = fields.Char(
        related='company_id.l10n_be_ebox_enterprise_client_id', readonly=False)
    l10n_be_ebox_enterprise_certificate_id = fields.Many2one(
        related='company_id.l10n_be_ebox_enterprise_certificate_id', readonly=False)

    def action_l10n_be_ebox_enterprise_test_connection(self):
        self.ensure_one()
        self.execute()
        try:
            # always request a new token, not the cached one: the test must reach the OAuth server
            self.company_id._l10n_be_ebox_enterprise_request_access_token(
                self.company_id._l10n_be_ebox_enterprise_get_config()
            )
        except (UserError, requests.RequestException, ValueError, KeyError) as e:
            _logger.warning("e-Box Enterprise connection test failed: %s", e)
            notification_type, message = 'danger', self.env._("Connection to e-Box Enterprise failed: %s", e)
        else:
            notification_type, message = 'success', self.env._("Connected to e-Box Enterprise.")
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': notification_type,
                'message': message,
                'sticky': notification_type == 'danger',
                'next': {'type': 'ir.actions.client', 'tag': 'reload_context'},
            },
        }
