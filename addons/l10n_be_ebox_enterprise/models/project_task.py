# Part of Odoo. See LICENSE file for full copyright and licensing details.

import logging

from odoo import api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class ProjectTask(models.Model):
    _inherit = 'project.task'

    ebox_enterprise_message_ids = fields.One2many(
        'l10n_be_ebox_enterprise.message', 'task_id', string="e-Box Enterprise Messages")
    ebox_enterprise_can_download_main_content = fields.Boolean(
        compute='_compute_ebox_enterprise_can_download_main_content')

    @api.depends('ebox_enterprise_message_ids.payload', 'ebox_enterprise_message_ids.main_content_downloaded')
    def _compute_ebox_enterprise_can_download_main_content(self):
        for task in self:
            task.ebox_enterprise_can_download_main_content = bool(task._ebox_enterprise_get_downloadable_messages())

    def _ebox_enterprise_get_downloadable_messages(self):
        return self.ebox_enterprise_message_ids.filtered(
            lambda message: message.has_main_content and not message.main_content_downloaded)

    def action_ebox_enterprise_download_main_content(self):
        """ Download the main content of every message of the task, each on its own: e-Box marks a message
        as read as soon as its main content is downloaded, so a later failure must not roll back the
        documents of the messages already downloaded.
        """
        self.ensure_one()
        messages = self._ebox_enterprise_get_downloadable_messages()
        if not messages:
            raise UserError(self.env._("This task has no e-Box message main document left to download."))
        failed = []
        for message in messages:
            try:
                with self.env.cr.savepoint():
                    message.action_download_main_content()
            except Exception as e:
                _logger.exception("e-Box Enterprise: downloading the main content of message %s failed", message.ebox_message_id)
                failed.append((message, e))
        if not failed:
            return True
        if len(failed) == len(messages):
            raise UserError(self.env._("The main document could not be downloaded from e-Box Enterprise: %s", failed[0][1]))
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'type': 'warning',
                'sticky': True,
                'message': self.env._(
                    "Some main documents could not be downloaded from e-Box Enterprise: %s",
                    ", ".join(message.subject or message.ebox_message_id for message, _e in failed),
                ),
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }
