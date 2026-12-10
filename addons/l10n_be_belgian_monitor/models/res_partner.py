# Part of Odoo. See LICENSE file for full copyright and licensing details.
import io
import logging
from collections import defaultdict
from datetime import datetime, time, timedelta
from time import sleep
from zoneinfo import ZoneInfo

import requests
from markupsafe import Markup
from odoo.addons.l10n_be_belgian_monitor import tools as bm
from odoo.exceptions import UserError
from odoo.tools.pdf import PdfFileReader, PdfFileWriter, PdfReadError

from odoo import Command, api, fields, models

_logger = logging.getLogger(__name__)

MAX_DOWNLOADS = 30 # Maximum number of PDFs downloaded per contact by the daily check
MAX_DOWNLOADS_INTERACTIVE = 10 # Maximum number of PDFs downloaded per contact by the button
TASK_WINDOW_DAYS = 365 # Documents dates older than this number of days do not create tasks

# Fields of the client contract project defined by the "Accounting Firm" industry, used if they exist.
PROJECT_ASSISTANTS_FIELD = 'x_assistant_ids'
PROJECT_REVIEWERS_FIELD = 'x_reviewer_ids'


def is_too_many_requests(error):
    response = getattr(error, 'response', None)
    return response is not None and response.status_code == 429


class ResPartner(models.Model):
    _inherit = 'res.partner'

    l10n_be_bm_enterprise_number = fields.Char(
        string="Belgian Enterprise Number",
        compute='_compute_l10n_be_bm_enterprise_number',
    )
    l10n_be_bm_monitored = fields.Boolean(
        string="Belgian Monitor Watch",
        copy=False,
        help="Check every day the new publications of this company in the Belgian Monitor.",
    )
    l10n_be_bm_last_check = fields.Datetime(string="Last Belgian Monitor Check", readonly=True, copy=False)
    l10n_be_bm_folder_id = fields.Many2one(
        'documents.document',
        string="Belgian Monitor Folder",
        readonly=True,
        copy=False,
        ondelete='set null',
    )
    l10n_be_bm_document_count = fields.Integer(compute='_compute_l10n_be_bm_document_count')

    @api.depends('additional_identifiers', 'commercial_partner_id')
    def _compute_l10n_be_bm_enterprise_number(self):
        for partner in self:
            # Base validates the enterprise number and deduces it from a Belgian VAT. Only the company is
            # watched: its contacts share its identifiers.
            is_company = partner.commercial_partner_id == partner
            partner.l10n_be_bm_enterprise_number = is_company and partner._get_additional_identifier('BE_EN')

    def _compute_l10n_be_bm_document_count(self):
        counts = dict(self.env['documents.document']._read_group(
            [('partner_id', 'in', self.ids), ('l10n_be_bm_reference', '!=', False)],
            groupby=['partner_id'],
            aggregates=['__count'],
        ))
        for partner in self:
            partner.l10n_be_bm_document_count = counts.get(partner, 0)

    def action_l10n_be_bm_check(self):
        """Watch the contacts: a single contact is checked right away, several contacts are checked in the
        background (the website only accepts a few requests per minute)."""
        partners = self.filtered('l10n_be_bm_enterprise_number')
        if not partners:
            raise UserError(self.env._("A Belgian VAT or enterprise number is required to check the Belgian Monitor."))
        partners.l10n_be_bm_monitored = True
        if len(partners) > 1:
            partners.sudo().l10n_be_bm_last_check = False
            self.env.ref('l10n_be_belgian_monitor.ir_cron_l10n_be_bm_check')._trigger()
            message = self.env._("The publications of %s contacts will be fetched in the background.", len(partners))
        else:
            try:
                message = partners._l10n_be_bm_check_publications(max_downloads=MAX_DOWNLOADS_INTERACTIVE)
            except requests.exceptions.RequestException as error:
                reason = self.env._("too many requests") if is_too_many_requests(error) else error
                raise UserError(self.env._("The Belgian Monitor could not be reached: %s", reason)) from error
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': self.env._("Belgian Monitor"),
                'message': message,
                'type': 'success',
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    def action_l10n_be_bm_open_documents(self):
        self.ensure_one()
        action = self.action_see_documents()
        action['domain'] = [('partner_id', '=', self.id), ('l10n_be_bm_reference', '!=', False)]
        return action

    @api.model
    def _cron_l10n_be_bm_check(self):
        partners = self.search([
            ('l10n_be_bm_monitored', '=', True),
            '|', ('l10n_be_bm_last_check', '=', False),
                 ('l10n_be_bm_last_check', '<', fields.Datetime.now() - timedelta(hours=20)),
        ], order='l10n_be_bm_last_check ASC NULLS FIRST, id').filtered('l10n_be_bm_enterprise_number')
        IrCron = self.env['ir.cron']
        IrCron._commit_progress(remaining=len(partners))
        for partner in partners:
            try:
                with self.env.cr.savepoint():
                    partner._l10n_be_bm_check_publications()
            except requests.exceptions.RequestException as error:
                _logger.warning("Belgian Monitor: the check of the contact %s failed: %s", partner.id, error)
                if is_too_many_requests(error):
                    # The website blocks this server for a while: the next run (tomorrow) will continue.
                    IrCron._commit_progress(1, remaining=0)
                    break
            except Exception:
                _logger.exception("Belgian Monitor: the check of the contact %s failed.", partner.id)
            if not IrCron._commit_progress(1):
                break

    def _l10n_be_bm_http_get(self, url, params=None):
        sleep(bm.REQUEST_INTERVAL)
        response = requests.get(url, params=params, timeout=30)
        response.raise_for_status()
        return response.content

    def _l10n_be_bm_fetch_publications(self):
        """Return the publications of the contact listed by the Belgian Monitor, newest first."""
        publications, page, last_page = [], 1, 1
        while page <= last_page:
            params = {'language': 'fr', 'btw': self.l10n_be_bm_enterprise_number, 'page': page}
            page_publications, last_page = bm.parse_publications(self._l10n_be_bm_http_get(bm.LIST_URL, params))
            publications += page_publications
            page += 1
        return publications

    def _l10n_be_bm_get_pdf(self, publication):
        """Return the PDF of a publication, None if invalid. A publication of the courts or the
        administrations is a page of the PDF of the whole issue: only that page is kept."""
        content = self._l10n_be_bm_http_get(publication['file_url'])
        if not content.startswith(b'%PDF'):
            return None
        if not publication['page']:
            return content
        try:
            page = PdfFileReader(io.BytesIO(content), strict=False).pages[publication['page'] - 1]
            # its links to the other pages of the issue would copy them all (and exceed the recursion limit)
            page.pop('/Annots', None)
            writer = PdfFileWriter()
            writer.add_page(page)
            stream = io.BytesIO()
            writer.write(stream)
        except (IndexError, PdfReadError, RecursionError):
            return None
        return stream.getvalue()

    def _l10n_be_bm_check_publications(self, max_downloads=MAX_DOWNLOADS):
        """Store the new publications of the contact in Documents (at most `max_downloads`, newest first),
        create their tasks and return the summary of the check."""
        self.ensure_one()
        publications = self._l10n_be_bm_fetch_publications()
        # the documents in the trash are not fetched again
        Document = self.env['documents.document'].sudo().with_context(active_test=False)
        stored_references = set(Document.search([
            ('partner_id', '=', self.id),
            ('l10n_be_bm_reference', 'in', [publication['reference'] for publication in publications]),
        ]).mapped('l10n_be_bm_reference'))
        new_publications = [p for p in publications if p['reference'] not in stored_references]

        documents = Document.browse()
        folder = tag = None
        for publication in new_publications[:max_downloads]:
            try:
                content = self._l10n_be_bm_get_pdf(publication)
            except requests.exceptions.HTTPError as error:
                if is_too_many_requests(error):
                    break  # the website blocks this server for a while: the next check continues
                _logger.warning("Belgian Monitor: %s could not be downloaded: %s", publication['pdf_url'], error)
                continue
            if not content:
                _logger.warning("Belgian Monitor: %s is not a valid PDF.", publication['pdf_url'])
                continue
            folder = folder or self._l10n_be_bm_get_folder()
            tag = tag or self._l10n_be_bm_get_tag('documents.tag', "Belgian Monitor")
            subject = publication['subject'].replace('/', '-')
            documents |= Document.create({
                'name': f"{publication['date']} - Belgian Monitor - {subject} - {publication['reference']}.pdf",
                'raw': content,
                'folder_id': folder.id,
                'partner_id': self.id,
                'owner_id': False,
                'tag_ids': [Command.link(tag.id)],
                'l10n_be_bm_reference': publication['reference'],
                'l10n_be_bm_publication_date': publication['date'],
                'l10n_be_bm_subject': publication['subject'],
                'l10n_be_bm_url': publication['pdf_url'],
            })

        self.sudo().l10n_be_bm_last_check = fields.Datetime.now()
        tasks = self._l10n_be_bm_create_tasks(documents)
        message = self.env._(
            "%(new)s new publication(s) and %(tasks)s task(s) created.",
            new=len(documents),
            tasks=len(tasks),
        )
        if len(documents) < len(new_publications):
            message += " " + self.env._("The other publications will be fetched by the next daily check.")
        if documents:
            self._message_log(body=self.env._("Belgian Monitor: %s", message))
        return message

    @api.model
    def _l10n_be_bm_get_record(self, xmlid, model, vals):
        """Return the record of `xmlid`, created with `vals` if it does not exist or is archived. It is not
        a data record: the modules loaded after this one can add required fields to its model (e.g.
        sale_timesheet to the projects), it could then not be created when this module is upgraded."""
        record = self.env.ref(xmlid, raise_if_not_found=False)
        record = record and record.sudo()
        if not record or not record.active:
            record = self.env[model].sudo().create(vals)
            self.env['ir.model.data'].sudo()._update_xmlids([{'xml_id': xmlid, 'record': record, 'noupdate': True}])
        return record

    def _l10n_be_bm_get_folder(self):
        """Return the folder of the contact, in the Belgian Monitor folder."""
        folder = self.sudo().l10n_be_bm_folder_id
        if not folder.active:
            root_folder = self._l10n_be_bm_get_record(
                'l10n_be_belgian_monitor.documents_folder_belgian_monitor',
                'documents.document',
                {'name': self.env._("Belgian Monitor"), 'type': 'folder', 'access_internal': 'edit', 'owner_id': False},
            )
            folder = self.env['documents.document'].sudo().create({
                'name': self.display_name,
                'type': 'folder',
                'folder_id': root_folder.id,
                'owner_id': False,
            })
            self.sudo().l10n_be_bm_folder_id = folder
        return folder

    @api.model
    def _l10n_be_bm_get_tag(self, model, name):
        Tag = self.env[model].sudo()
        return Tag.search([('name', '=ilike', name)], limit=1) or Tag.create({'name': name})

    def _l10n_be_bm_get_project(self):
        """Return the client contract project (the last project of the contact), or the Belgian Monitor
        project if the contact has none."""
        project = self.env['project.project'].sudo().search([
            ('partner_id', 'child_of', self.commercial_partner_id.id),
            ('is_template', '=', False),
        ], order='id desc', limit=1)
        return project or self._l10n_be_bm_get_record(
            'l10n_be_belgian_monitor.project_project_belgian_monitor',
            'project.project',
            {'name': self.env._("Belgian Monitor"), 'user_id': False},
        )

    @api.model
    def _l10n_be_bm_get_project_users(self, project, fname):
        """Return the internal users of a field of the project (users or partners), if it exists."""
        if fname not in project._fields:
            return self.env['res.users']
        return project[fname].user_ids.filtered(lambda user: not user.share)

    @api.model
    def _l10n_be_bm_get_deadline(self, publication_date, days, business_days, company):
        """Return the publication date + `days` (business) days, at 17:00 in the timezone of the company.
        The business days follow the working schedule of the company, public holidays included."""
        tz = ZoneInfo(company.tz or 'UTC')
        deadline = publication_date + timedelta(days=days)
        calendar = company.resource_calendar_id.with_company(company)
        if business_days and calendar:
            start = datetime.combine(publication_date + timedelta(days=1), time.min, tzinfo=tz)
            if end := calendar.plan_days(days, start, compute_leaves=True):
                deadline = end.astimezone(tz).date()
        return datetime.combine(deadline, time(17, 0), tzinfo=tz).astimezone(ZoneInfo('UTC')).replace(tzinfo=None)

    def _l10n_be_bm_get_task_description(self, documents):
        lines = Markup().join(
            Markup('<li><a href="%s" target="_blank">%s</a></li>') % (document.l10n_be_bm_url, document.name)
            for document in documents
        )
        return Markup('<p>%s</p><ul>%s</ul>') % (
            self.env._("New publication(s) of %s in the Belgian Monitor:", self.display_name),
            lines,
        )

    def _l10n_be_bm_create_tasks(self, documents):
        """Create the tasks of the matrix for the new publications of the last year, in the project of the
        contact. The publications of the same day (e.g. the French and Dutch versions of a deed) share their
        tasks."""
        Task = self.env['project.task'].sudo()
        min_date = fields.Date.context_today(self) - timedelta(days=TASK_WINDOW_DAYS)
        documents = documents.filtered(lambda document: document.l10n_be_bm_publication_date >= min_date)
        if not documents:
            return Task
        project = self._l10n_be_bm_get_project()
        company = project.company_id or self.env.company
        # the file managers: the assistants of the project if defined, its manager otherwise
        file_managers = self._l10n_be_bm_get_project_users(project, PROJECT_ASSISTANTS_FIELD) or project.user_id
        reviewers = self._l10n_be_bm_get_project_users(project, PROJECT_REVIEWERS_FIELD)
        tags = self._l10n_be_bm_get_tag('project.tags', "Legal")
        tags |= self._l10n_be_bm_get_tag('project.tags', "Belgian Monitor")
        # The task matrix, by scenario (see `tools.get_scenarios`): name, deadline in days, in business
        # days, and urgent (high priority, assigned to the reviewers too).
        matrix = {
            'baseline': (self.env._("Belgian Monitor publication check"), 5, True, False),
            'change': (self.env._("Belgian Monitor change check"), 20, False, False),
            'office': (self.env._("Registered office transfer check"), 10, True, False),
            'legal_status': (self.env._("Legal Status change check"), 1, True, True),
        }
        tasks_vals, tasks_documents = [], []
        for publication_date, date_documents in sorted(documents.grouped('l10n_be_bm_publication_date').items()):
            documents_by_scenario = defaultdict(lambda: documents.browse())
            for document in date_documents:
                for scenario in bm.get_scenarios(document.l10n_be_bm_subject):
                    documents_by_scenario[scenario] |= document
            for scenario, (name, days, business_days, urgent) in matrix.items():
                if not (scenario_documents := documents_by_scenario.get(scenario)):
                    continue
                users = (file_managers | reviewers) if urgent else file_managers
                tasks_vals.append({
                    'name': f"{name} - {publication_date}",
                    'project_id': project.id,
                    'partner_id': self.id,
                    'user_ids': [Command.set(users.ids)],
                    'tag_ids': [Command.set(tags.ids)],
                    'priority': '2' if urgent else '0',
                    'date_deadline': self._l10n_be_bm_get_deadline(publication_date, days, business_days, company),
                    'description': self._l10n_be_bm_get_task_description(scenario_documents),
                })
                tasks_documents.append(scenario_documents)

        tasks = Task.create(tasks_vals)
        for task, task_documents in zip(tasks, tasks_documents):
            # the files of the documents are linked, not copied
            task.message_post(
                body=self.env._("Publication(s) of the Belgian Monitor"),
                attachment_ids=task_documents.attachment_id.ids,
                subtype_xmlid='mail.mt_note',
            )
        return tasks
