# Part of Odoo. See LICENSE file for full copyright and licensing details.

import logging

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain

_logger = logging.getLogger(__name__)


class ResPartner(models.Model):
    _inherit = 'res.partner'

    official_document_sync_enabled = fields.Boolean(
        string="Daily Sync",
        help="Include this client in the daily automatic fetch of official documents.",
    )
    official_document_project_id = fields.Many2one(
        'project.project',
        string="Official Documents Project",
        help="Project in which the tasks of the official documents are created. "
             "If empty, the most recent project of the contact is used.",
    )

    # -------------------------------------------------------------------------
    # ACTIONS
    # -------------------------------------------------------------------------

    def action_official_document_sync(self):
        if not self:
            raise UserError(self.env._("No contact has been selected."))
        result = self._official_document_global_sync()

        message_count = sum(len(msgs) for per_partner in result['messages'].values() for msgs in per_partner.values())
        failed = result['failed']
        no_project = result['no_project']
        message = self.env._("%(count)s new message(s) fetched.", count=message_count)
        for integration in failed:
            message += self.env._(
                "\nFailed in %(integration)s for: %(partners)s",
                integration=integration,
                partners=", ".join(failed[integration].mapped('display_name')),
            )
        if no_project:
            message += self.env._(
                "\nNot synchronized, no project for: %(partners)s",
                partners=", ".join(no_project.mapped('display_name')),
            )
        is_warning = any(failed.values()) or bool(no_project)

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': self.env._("Official Documents"),
                'message': message,
                'type': 'warning' if is_warning else 'success',
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    # -------------------------------------------------------------------------
    # CRON
    # -------------------------------------------------------------------------

    @api.model
    def _get_official_document_cron_domain(self):
        return Domain([
            ('official_document_sync_enabled', '=', True),
            '|', ('official_document_project_id', '!=', False), ('project_ids', '!=', False),
        ])

    @api.model
    def _cron_official_document_sync(self, batch_size=50):
        partners = self.search(self._get_official_document_cron_domain(), order='id')
        self.env['ir.cron']._commit_progress(remaining=len(partners))
        for start in range(0, len(partners), batch_size):
            batch = partners[start:start + batch_size]
            batch._official_document_global_sync()
            if not self.env['ir.cron']._commit_progress(len(batch)):
                break

    # -------------------------------------------------------------------------
    # SYNC LOGIC
    # -------------------------------------------------------------------------

    def _official_document_get_project(self):
        """ Project in which the tasks of the official documents of the partner are created:
        the one set on the partner, else its most recent project.
        """
        self.ensure_one()
        if not self.official_document_project_id and \
            (project := self.project_ids.sorted(
                lambda project: (project.create_date, project.id), reverse=True,
            )[:1]):
            self.official_document_project_id = project.id
        return self.official_document_project_id

    def _official_document_global_sync(self):
        result = {'messages': {}, 'failed': {}, 'no_project': self.browse()}
        for partner in self:
            if not partner._official_document_get_project():
                result['no_project'] |= partner
                continue
            for integration_name, integration in partner._sync_partner_documents().items():
                if integration.get('status') == 'success':
                    result['messages'].setdefault(integration_name, {})[partner] = integration.get('messages')
                else:
                    result['failed'][integration_name] = result['failed'].get(integration_name, self.browse()) | partner
        return result

    def _sync_partner_documents(self):
        self.ensure_one()
        return {}

    # -------------------------------------------------------------------------
    # DOCUMENTS
    # -------------------------------------------------------------------------

    @api.model
    def _official_document_get_folder(self, xmlid, vals):
        """ Return the folder of the given xmlid. When it was deleted or trashed, create a new one
        from `vals` and point the xmlid to it, so that it is found again next time.
        """
        folder = self.env.ref(xmlid, raise_if_not_found=False)
        if folder and folder._name == 'documents.document' and folder.active:
            return folder
        folder = self.env['documents.document'].sudo().create({'type': 'folder', 'access_internal': 'edit', **vals})
        self.env['ir.model.data'].sudo()._update_xmlids([{'xml_id': xmlid, 'record': folder, 'noupdate': True}])
        return folder.sudo(False)

    @api.model
    def _official_document_get_root_folder(self):
        """ "Official Documents" folder, parent of the folder of every integration. """
        return self._official_document_get_folder(
            'official_document_project.documents_folder_official_document',
            {'name': self.env._("Official Documents")},
        )
