# Part of Odoo. See LICENSE file for full copyright and licensing details.
import io
import logging
import re
from datetime import date, datetime, time, timedelta
from urllib.parse import urljoin

import requests
from lxml import html
from odoo.exceptions import UserError
from odoo.tools import remove_accents
from odoo.tools.pdf import PdfFileReader, PdfFileWriter, PdfReadError

from odoo import Command, api, fields, models

_logger = logging.getLogger(__name__)

LIST_URL = 'https://www.ejustice.just.fgov.be/cgi_tsv/list.pl'
MAX_AGE_DAYS = 365  # Only the publications of the last year are fetched.

# Fields of the client project defined by the "Accounting Firm" industry, used if they exist.
PROJECT_ASSISTANTS_FIELD = 'x_assistant_ids'
PROJECT_REVIEWERS_FIELD = 'x_reviewer_ids'


def parse_publications(content) -> list[dict[str]]:
    """Return the publications listed by a page of the Belgian Monitor search, newest first:
    dicts with their ``date``, ``reference``, ``subject``, ``url`` (of the PDF) and ``page`` (in the PDF).
    The publications without PDF are skipped.
    """
    publications: list[dict[str]] = []
    for item in html.fromstring(content).xpath('//div[@class="list-item"]'):
        # The title link stops at the nested link to the PDF (invalid HTML):
        # its lines are the address, the enterprise number, the subject and "YYYY-MM-DD / number".
        titles = item.xpath('.//a[@class="list-item--title"]/text()')
        lines = [line for text in titles if (line := ' '.join(text.split()))]
        hrefs = item.xpath('.//a[contains(@href, "/tsv_pdf/") or contains(@href, "/mopdf/")]/@href')
        match = len(lines) > 1 and re.match(r'(\d{4}-\d{2}-\d{2})\s*/\s*(\d+)', lines[-1])
        if not match or not hrefs:
            continue
        # a deed has its own PDF, a publication of a court is a page of the PDF of the issue
        url, _sep, fragment = urljoin(LIST_URL, hrefs[0]).partition('#')
        page = re.fullmatch(r'Page(\d+)', fragment, re.IGNORECASE)
        publications.append({
            'date': date.fromisoformat(match[1]),
            'reference': match[2] if page else url.rsplit('/', 1)[-1].removesuffix('.pdf'),
            'subject': lines[-2],
            'url': url,
            'page': int(page[1]) if page else None,
        })
    return publications


class ResPartner(models.Model):
    _inherit = 'res.partner'

    l10n_be_bm_monitored = fields.Boolean(
        string="Belgian Monitor Watch",
        copy=False,
        help="Check every day the new publications of this company in the Belgian Monitor.",
    )
    l10n_be_bm_last_check = fields.Datetime(string="Last Belgian Monitor Check", readonly=True, copy=False)

    def action_l10n_be_bm_check(self) -> dict[str]:
        """Have the cron check the publications of the companies now, and every day from now on."""
        partners = self.commercial_partner_id.filtered(lambda partner: partner._get_additional_identifier('BE_EN'))
        if not partners:
            raise UserError(self.env._("A Belgian VAT or enterprise number is required to check the Belgian Monitor."))
        cron = self.env.ref('l10n_be_belgian_monitor.ir_cron_l10n_be_bm_check')
        if not cron.sudo().active:  # it would not be triggered
            raise UserError(self.env._("The scheduled action checking the Belgian Monitor is disabled. Ask your administrator to enable it."))
        # the companies already checked today are checked again
        partners.write({'l10n_be_bm_monitored': True, 'l10n_be_bm_last_check': False})
        cron._trigger()
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': self.env._("Belgian Monitor"),
                'message': self.env._("The publications are being checked in the background."),
                'type': 'info',
                'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    @api.model
    def _cron_l10n_be_bm_check(self) -> None:
        # the companies not checked today: a run stopped by its time limit is continued by the next one
        partners = self.search([
            ('l10n_be_bm_monitored', '=', True),
            '|', ('l10n_be_bm_last_check', '=', False),
                 ('l10n_be_bm_last_check', '<', fields.Datetime.now() - timedelta(hours=23)),
        ]).filtered(lambda partner: partner._get_additional_identifier('BE_EN'))
        IrCron = self.env['ir.cron']
        IrCron._commit_progress(remaining=len(partners))
        with requests.Session() as session:
            for partner in partners:
                try:
                    with self.env.cr.savepoint():
                        partner._l10n_be_bm_check_publications(session)
                except Exception:
                    _logger.exception("Belgian Monitor: the check of the contact %s failed.", partner.id)
                    partner.l10n_be_bm_last_check = fields.Datetime.now()  # retried tomorrow
                if not IrCron._commit_progress(1):
                    break

    def _l10n_be_bm_http_get(self, session, url, params=None):
        response = session.get(url, params=params, timeout=30)
        response.raise_for_status()
        return response.content

    def _l10n_be_bm_get_pdf(self, session, publication):
        """Return the PDF of a publication, None if invalid (only its page of the PDF of a whole issue)."""
        content = self._l10n_be_bm_http_get(session, publication['url'])
        if not content or not content.startswith(b'%PDF'):
            return None
        if not publication['page']:
            return content
        try:
            page = PdfFileReader(io.BytesIO(content), strict=False).pages[publication['page'] - 1]
            page.pop('/Annots', None)  # its links to the other pages of the issue would copy them all
            writer = PdfFileWriter()
            writer.add_page(page)
            stream = io.BytesIO()
            writer.write(stream)
        except (IndexError, PdfReadError, RecursionError):
            return None
        return stream.getvalue()

    def _l10n_be_bm_check_publications(self, session):
        """Store the new publications of the last year of the company in Documents and create their tasks."""
        self.ensure_one()
        Document = self.env['documents.document']
        min_date = fields.Date.context_today(self) - timedelta(days=MAX_AGE_DAYS)
        # the first page lists the last 100 publications
        params = {'language': 'fr', 'btw': self._get_additional_identifier('BE_EN'), 'page': 1}
        publications = [
            p for p in parse_publications(self._l10n_be_bm_http_get(session, LIST_URL, params)) if p['date'] >= min_date
        ]
        # the documents in the trash are not fetched again
        known_references = Document.with_context(active_test=False).search([
            ('partner_id', '=', self.id),
            ('l10n_be_bm_reference', 'in', [p['reference'] for p in publications]),
        ]).mapped('l10n_be_bm_reference')
        project = self.env['project.project'].search(
            [('partner_id', 'child_of', self.id), ('is_template', '=', False)],
            order='id desc',
            limit=1,
        )
        for publication in [p for p in publications if p['reference'] not in known_references]:
            if not (content := self._l10n_be_bm_get_pdf(session, publication)):
                continue
            task = self._l10n_be_bm_create_task(publication, project)
            Document.create({
                'name': "{date} - Belgian Monitor - {subject} - {reference}.pdf".format_map(publication),
                'raw': content,
                'folder_id': self._l10n_be_bm_get_folder(project).id,
                'partner_id': self.id,
                'owner_id': False,
                'tag_ids': [Command.set(self._l10n_be_bm_get_record('documents.tag', "Belgian Monitor").ids)],
                'l10n_be_bm_reference': publication['reference'],
                # in the documents of the task of the publication
                'res_model': 'project.task',
                'res_id': task.id,
            })
        self.l10n_be_bm_last_check = fields.Datetime.now()

    def _l10n_be_bm_get_folder(self, project):
        """Return the Legal folder of the publications in the Projects folder,
        or in the company folder if no Projects folder exists.
        The folder is created if it doesn't exist."""
        Document = self.env['documents.document']
        parent = project.documents_folder_id or self.env.company.documents_project_folder_id
        return Document.search([
            ('type', '=', 'folder'),
            ('shortcut_document_id', '=', False),
            ('folder_id', '=', parent.id),
            ('name', '=', "Legal"),
        ], limit=1) or Document.create({
            'name': "Legal",
            'type': 'folder',
            'folder_id': parent.id,
            'owner_id': False,
        })

    def _l10n_be_bm_get_task_type(self, subject):
        """Return the task type of a publication:
        name, deadline in days, is in business days, and is urgent."""
        rubrics = remove_accents(subject).upper().split(' - ')
        task_types = [
            (self.env._("Legal Status change check"), 1, True, True, (
                'RUBRIQUE FIN', 'CESSATION', 'FAILLITE', 'DISSOLUTION JUDICIAIRE',
                'CLOTURE DE LIQUIDATION', 'CLOTURE DE LA LIQUIDATION',
                'RUBRIEK EINDE', 'STOPZETTING', 'FAILLISSEMENT', 'GERECHTELIJKE ONTBINDING',
                'SLUITING VEREFFENING', 'SLUITING VAN DE VEREFFENING', 'AFSLUITING VEREFFENING',
                'AFSLUITING VAN DE VEREFFENING',
            )),
            (self.env._("Registered office transfer check"), 10, True, False, (
                'SIEGE SOCIAL', 'MAATSCHAPPELIJKE ZETEL',
            )),
            (self.env._("Belgian Monitor change check"), 20, False, False, (
                'DEMISSION', 'NOMINATION', 'CAPITAL', 'ACTIONS', 'OBJET', 'DENOMINATION',
                'ONTSLAG', 'BENOEMING', 'KAPITAAL', 'AANDELEN', 'DOEL', 'BENAMING',
            )),
        ]
        for name, days, business_days, urgent, words in task_types:
            if any(rubric.startswith(words) for rubric in rubrics):
                return name, days, business_days, urgent
        return self.env._("Belgian Monitor publication check"), 5, True, False

    def _l10n_be_bm_create_task(self, publication, project):
        """Create and return the task in its project of a new publication of the company,
        or the task in the Belgian Monitor project if the company has no projects."""
        project = project or self._l10n_be_bm_get_record('project.project', "Belgian Monitor", user_id=False)
        Users = self.env['res.users']
        assistants = project[PROJECT_ASSISTANTS_FIELD].user_ids if PROJECT_ASSISTANTS_FIELD in project else Users
        reviewers = project[PROJECT_REVIEWERS_FIELD].user_ids if PROJECT_REVIEWERS_FIELD in project else Users
        file_managers = assistants or project.user_id
        tags = self._l10n_be_bm_get_record('project.tags', "Legal")
        tags |= self._l10n_be_bm_get_record('project.tags', "Belgian Monitor")
        name, days, business_days, urgent = self._l10n_be_bm_get_task_type(publication['subject'])
        deadline = publication['date'] + timedelta(days=days)
        calendar = self.env.company.resource_calendar_id
        if business_days and calendar:
            start = datetime.combine(publication['date'] + timedelta(days=1), time.min)
            deadline = calendar.plan_days(days, start, compute_leaves=True)
        return self.env['project.task'].create({
            'name': f"{name} - {publication['date']}",
            'project_id': project.id,
            'partner_id': self.id,
            'user_ids': [Command.set((file_managers | reviewers if urgent else file_managers).ids)],
            'tag_ids': [Command.set(tags.ids)],
            'priority': '2' if urgent else '0',
            'date_deadline': deadline,
        })

    @api.model
    def _l10n_be_bm_get_record(self, model, name, **vals):
        """Return the record of `model` named `name`, created with `vals` if there is none."""
        Model = self.env[model]
        return Model.search([('name', '=', name)], limit=1) or Model.create({'name': name, **vals})
