# Part of Odoo. See LICENSE file for full copyright and licensing details.
import io
from datetime import date, datetime
from unittest.mock import patch

import requests
from odoo.addons.base.tests.test_ir_cron import CronMixinCase
from odoo.addons.l10n_be_belgian_monitor.models.res_partner import (
    LIST_URL,
    parse_publications,
)
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, freeze_time, new_test_user, tagged
from odoo.tools.pdf import PdfFileReader, PdfFileWriter

RUBRIQUE_FIN = "RUBRIQUE FIN (CESSATION, ANNULATION CESSATION, NULLITE, CONC, REORGANISATION JUDICIAIRE, ETC...)"

LIST_ITEM = """
<A name="SUM{index}"></a><div class="list-item">
<div class="list-item--content">
<p class="list-item--subtitle">
{index}) <font color=blue>ODOO</font>&nbsp;&nbsp;SA
</p>
<a href="article.pl?language=fr&btw_search=477472701&page=1&la_search=f&caller=list&={index}&btw=477472701" class="list-item--title">
CHAUSSEE DE NAMUR 40 1367 RAMILLIES
<br>
477.472.701
<br>
{subject}
<br>
{reference_line}  &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;{pdf_link}
<br>
<br>
</a>
</div>
<a href="article.pl?language=fr&btw_search=477472701&page=1&la_search=f&caller=list&={index}&btw=477472701" class="button button-outlined read-more">
DETAIL
</a>
</div>
"""


def make_pdf(pages=1):
    writer = PdfFileWriter()
    for _page in range(pages):
        writer.add_blank_page(width=72, height=72)
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


def make_list_page(publications):
    """Mimic a page of https://www.ejustice.just.fgov.be/cgi_tsv/list.pl (in ISO-8859-1).

    :param publications: list of (date, reference, subject[, page]): with a page, the publication
        is a page of the issue of the day, otherwise a deed of the annexes
    """
    items = []
    for index, (pub_date, reference, subject, *page) in enumerate(publications, start=1):
        if page:
            pdf_link = f'<a class="standard" href="/mopdf/{pub_date:%Y/%m/%d}_1.pdf#Page{page[0]}" target="_blank">IMAGE</a>'
            reference_line = f'{pub_date.isoformat()} / {reference}'
        elif isinstance(pub_date, date):
            pdf_link = f'<a class="standard" href="/tsv_pdf/{pub_date:%Y/%m/%d}/{reference}.pdf" target="_blank">IMAGE</a>'
            reference_line = f'{pub_date.isoformat()} / 0{reference[2:]}'
        else:  # very old publication, without PDF
            pdf_link = ''
            reference_line = f'{pub_date} / {reference}'
        items.append(LIST_ITEM.format(
            index=index, subject=subject, reference_line=reference_line, pdf_link=pdf_link))
    return f"""<!doctype html>
<html lang="en"><head><meta charset="iso-8859-1" /><title>Annexe Personnes morales</title></head>
<body>
<div class="list-content"><div class="list">{''.join(items)}</div></div>
</body></html>""".encode('iso-8859-1')


@freeze_time('2026-12-08 10:00:00')
@tagged('post_install', '-at_install')
class TestBelgianMonitor(TransactionCase, CronMixinCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.tz = 'Europe/Brussels'
        cls.manager = new_test_user(cls.env, login='bm_manager', groups='project.group_project_manager')
        cls.reviewer = new_test_user(cls.env, login='bm_reviewer', groups='project.group_project_user')
        cls.partner = cls._create_company("Odoo SA", 'BE0477472701')
        cls.project = cls.env['project.project'].create({
            'name': "Odoo SA - Accounting",
            'partner_id': cls.partner.id,
            'user_id': cls.manager.id,
            'favorite_user_ids': [(6, 0, cls.reviewer.ids)],
        })

    @classmethod
    def _create_company(cls, name, vat=False, **vals):
        return cls.env['res.partner'].create({
            'name': name,
            'is_company': True,
            'country_id': cls.env.ref('base.be').id,
            'vat': vat,
            **vals,
        })

    def setUp(self):
        super().setUp()
        self.publications = [
            (date(2026, 12, 4), '152335', RUBRIQUE_FIN, 2),  # page 2 of the issue of the day
            (date(2026, 12, 1), '26123457', "DEMISSIONS, NOMINATIONS"),
            (date(2026, 11, 25), '26120001', "SIEGE SOCIAL"),
            (date(2026, 11, 20), '26110001', "ADRESSE AUTRE QUE SIEGE SOCIAL"),
            (date(2025, 12, 1), '25120101', "STATUTS (TRADUCTION, COORDINATION, AUTRES MODIFICATIONS)"),
            ('1999', '609', "RUBRIQUE CONSTITUTION (NOUVELLE PERSONNE MORALE, OUVERTURE SUCCURSALE, ETC...)"),
        ]
        self.startPatcher(patch.object(
            type(self.env['res.partner']),
            '_l10n_be_bm_http_get',
            side_effect=self._fake_http_get,
        ))
        # the reviewers of the client project are its favorite users
        self.startPatcher(patch(
            'odoo.addons.l10n_be_belgian_monitor.models.res_partner.PROJECT_REVIEWERS_FIELD',
            'favorite_user_ids',
        ))

    def _fake_http_get(self, session, url, params=None):
        if url != LIST_URL:
            return make_pdf(pages=3 if '/mopdf/' in url else 1)
        if params['btw'] != '0477472701':
            raise requests.exceptions.ConnectionError("Connection refused")
        return make_list_page(self.publications)

    def test_parse_publications(self):
        self.assertEqual(parse_publications(make_list_page([
            (date(2026, 12, 7), '152335', RUBRIQUE_FIN, 189),
            (date(2026, 11, 27), '26389660', "STATUTEN (VERTALING, COÖRDINATIE, OVERIGE WIJZIGINGEN)"),
            ('1989', '085808', "ME. - JAARREKENING 31.12.88"),
        ])), [{
            'date': date(2026, 12, 7),
            'reference': '152335',
            'subject': RUBRIQUE_FIN,
            'url': 'https://www.ejustice.just.fgov.be/mopdf/2026/12/07_1.pdf',
            'page': 189,
        }, {
            'date': date(2026, 11, 27),
            'reference': '26389660',
            'subject': "STATUTEN (VERTALING, COÖRDINATIE, OVERIGE WIJZIGINGEN)",
            'url': 'https://www.ejustice.just.fgov.be/tsv_pdf/2026/11/27/26389660.pdf',
            'page': None,
        }])

    def test_task_type(self):
        """The task of a publication is of the first type, by priority, of its rubrics."""
        publication, change, office, legal_status = (
            "Belgian Monitor publication check",
            "Belgian Monitor change check",
            "Registered office transfer check",
            "Legal Status change check",
        )
        for subject, expected in [
            ("DEMISSIONS, NOMINATIONS", change),
            ("ONTSLAGEN - BENOEMINGEN - STATUTEN (VERTALING, COÖRDINATIE, OVERIGE WIJZIGINGEN, …)", change),
            ("STATUTS (TRADUCTION, COORDINATION, AUTRES MODIFICATIONS, …) - CAPITAL, ACTIONS", change),
            ("DÉNOMINATION - OBJET", change),
            ("SIEGE SOCIAL - DEMISSIONS, NOMINATIONS", office),
            ("MAATSCHAPPELIJKE ZETEL", office),
            ("ADRESSE AUTRE QUE SIEGE SOCIAL", publication),
            ("ADRESSEN ANDERS DAN MAATSCHAPPELIJKE ZETEL", publication),
            ("FAILLITE", legal_status),
            ("RUBRIEK EINDE (STOPZETTING, INTREKKING STOPZETTING, NIETIGHEID, GER. AK., ENZ...)", legal_status),
            ("DEMISSIONS, NOMINATIONS - SIEGE SOCIAL - CLOTURE DE LIQUIDATION", legal_status),
            ("RUBRIQUE RESTRUCTURATION (FUSION, SCISSION, TRANSFERT PATRIMOINE, ETC...)", publication),
        ]:
            with self.subTest(subject=subject):
                self.assertEqual(self.partner._l10n_be_bm_get_task_type(subject)[0], expected)

    def test_check_publications(self):
        self.partner._l10n_be_bm_check_publications(session=None)
        self.assertEqual(self.partner.l10n_be_bm_last_check, datetime(2026, 12, 8, 10))

        # The publications of the last year having a PDF are stored: of the issue of the day, only the page.
        documents = self.env['documents.document'].search([('partner_id', '=', self.partner.id)])
        self.assertEqual(sorted(documents.mapped('name')), [
            "2026-11-20 - Belgian Monitor - ADRESSE AUTRE QUE SIEGE SOCIAL - 26110001.pdf",
            "2026-11-25 - Belgian Monitor - SIEGE SOCIAL - 26120001.pdf",
            "2026-12-01 - Belgian Monitor - DEMISSIONS, NOMINATIONS - 26123457.pdf",
            f"2026-12-04 - Belgian Monitor - {RUBRIQUE_FIN} - 152335.pdf",
        ])
        # in a new Legal folder of the folder of the client project
        self.assertRecordValues(documents.folder_id, [{'name': "Legal", 'folder_id': self.project.documents_folder_id.id}])
        self.assertEqual(documents.tag_ids.mapped('name'), ["Belgian Monitor"])
        court_document = documents.filtered(lambda document: document.l10n_be_bm_reference == '152335')
        self.assertEqual(len(PdfFileReader(io.BytesIO(bytes(court_document.raw))).pages), 1)

        # The business days follow the working schedule of the company: they end at 16:00 in Brussels.
        tasks = self.env['project.task'].search([('project_id', '=', self.project.id)], order='date_deadline, id')
        manager, manager_and_reviewer = self.manager.ids, (self.manager | self.reviewer).ids
        self.assertRecordValues(tasks, [
            {'name': "Belgian Monitor publication check - 2026-11-20", 'date_deadline': datetime(2026, 11, 27, 15), 'priority': '0', 'user_ids': manager},
            {'name': "Legal Status change check - 2026-12-04", 'date_deadline': datetime(2026, 12, 7, 15), 'priority': '2', 'user_ids': manager_and_reviewer},
            {'name': "Registered office transfer check - 2026-11-25", 'date_deadline': datetime(2026, 12, 9, 15), 'priority': '0', 'user_ids': manager},
            {'name': "Belgian Monitor change check - 2026-12-01", 'date_deadline': datetime(2026, 12, 21), 'priority': '0', 'user_ids': manager},
        ])
        for task in tasks:
            self.assertEqual(sorted(task.tag_ids.mapped('name')), ["Belgian Monitor", "Legal"])

        # Each file is linked to the task it triggers (in its documents and attachments), not posted in its chatter.
        self.assertEqual(set(documents.mapped('res_model')), {'project.task'})
        self.assertEqual(
            {document.l10n_be_bm_reference: document.res_id for document in documents},
            {'26110001': tasks[0].id, '152335': tasks[1].id, '26120001': tasks[2].id, '26123457': tasks[3].id},
        )
        self.assertEqual(tasks.mapped('document_count'), [1, 1, 1, 1])
        self.assertRecordValues(court_document.attachment_id, [{'res_model': 'project.task', 'res_id': tasks[1].id}])
        self.assertFalse(tasks.message_ids.attachment_ids)

        self.partner._l10n_be_bm_check_publications(session=None)
        self.assertEqual(self.env['documents.document'].search_count([('partner_id', '=', self.partner.id)]), 4)
        self.assertEqual(self.env['project.task'].search_count([('project_id', '=', self.project.id)]), 4)

    def test_check_publications_several_rubrics(self):
        """A publication of several rubrics has a single task, of the first type by priority.
        The Legal folder of the project folder is reused."""
        legal_folder = self.env['documents.document'].create({
            'name': "Legal",
            'type': 'folder',
            'folder_id': self.project.documents_folder_id.id,
        })
        self.publications = [(date(2026, 12, 1), '26123457', "DEMISSIONS, NOMINATIONS - SIEGE SOCIAL")]
        self.partner._l10n_be_bm_check_publications(session=None)
        task = self.env['project.task'].search([('project_id', '=', self.project.id)])
        self.assertEqual(task.mapped('name'), ["Registered office transfer check - 2026-12-01"])
        document = self.env['documents.document'].search([('partner_id', '=', self.partner.id)])
        self.assertRecordValues(document, [{'folder_id': legal_folder.id, 'res_model': 'project.task', 'res_id': task.id}])

    def test_check_publications_assistants(self):
        """The assistants of the client project are the file managers when defined."""
        self.publications = [(date(2026, 12, 4), '26125555', "FAILLITE")]
        with patch('odoo.addons.l10n_be_belgian_monitor.models.res_partner.PROJECT_ASSISTANTS_FIELD', 'favorite_user_ids'):
            self.partner._l10n_be_bm_check_publications(session=None)
        tasks = self.env['project.task'].search([('project_id', '=', self.project.id)])
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks.user_ids, self.reviewer)

    def test_check_publications_without_project(self):
        """The tasks of a company without project are created in the Belgian Monitor project,
        its files in the Legal folder of the Projects folder."""
        self.project.partner_id = False
        self.publications = [(date(2026, 12, 4), '26125555', "DEMISSIONS, NOMINATIONS")]
        self.partner._l10n_be_bm_check_publications(session=None)
        tasks = self.env['project.task'].search([('partner_id', '=', self.partner.id)])
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks.project_id.name, "Belgian Monitor")
        self.assertFalse(tasks.user_ids)
        document = self.env['documents.document'].search([('partner_id', '=', self.partner.id)])
        self.assertRecordValues(document, [{'res_model': 'project.task', 'res_id': tasks.id}])
        self.assertRecordValues(document.folder_id, [{
            'name': "Legal",
            'folder_id': self.env.company.documents_project_folder_id.id,
        }])

    def test_action(self):
        """The action has the companies checked by the cron, even the ones already checked today."""
        user = new_test_user(self.env, login='bm_contacts', groups='base.group_user,base.group_partner_manager')
        self.partner.l10n_be_bm_last_check = datetime(2026, 12, 8, 9)
        companies = self.partner | self._create_company("Other", 'BE0400378485')
        without_number = self._create_company("No VAT")
        # the item of the Actions menu of the contacts
        server_action = self.env.ref('l10n_be_belgian_monitor.action_l10n_be_bm_check').with_user(user)
        with self.capture_triggers('l10n_be_belgian_monitor.ir_cron_l10n_be_bm_check') as capture:
            action = server_action.with_context(active_model='res.partner', active_ids=(companies | without_number).ids).run()
        self.assertEqual(action['tag'], 'display_notification')
        self.assertEqual(len(capture.records), 1)
        self.assertRecordValues(companies, [{'l10n_be_bm_monitored': True, 'l10n_be_bm_last_check': False}] * 2)
        self.assertFalse(without_number.l10n_be_bm_monitored)

        with self.assertRaisesRegex(UserError, "enterprise number is required"):
            without_number.action_l10n_be_bm_check()
        self.env.ref('l10n_be_belgian_monitor.ir_cron_l10n_be_bm_check').active = False
        with self.assertRaisesRegex(UserError, "is disabled"):
            companies.action_l10n_be_bm_check()

    def test_action_menu(self):
        """The action is in the Actions menu of all the views of the contacts, for the users who can edit them."""
        action = self.env.ref('l10n_be_belgian_monitor.action_l10n_be_bm_check')
        manager = new_test_user(self.env, login='bm_contacts', groups='base.group_user,base.group_partner_manager')
        employee = new_test_user(self.env, login='bm_employee', groups='base.group_user')
        for user, expected in ((manager, True), (employee, False)):
            views = self.env['res.partner'].with_user(user).get_views(
                [(False, 'kanban'), (False, 'list'), (False, 'form')], {'toolbar': True},
            )['views']
            for view_type, view in views.items():
                with self.subTest(user=user.login, view_type=view_type):
                    self.assertEqual(action.id in [item['id'] for item in view['toolbar'].get('action', [])], expected)

    def test_cron(self):
        """The monitored companies are checked every day; a failed check is retried the next day."""
        self.partner.l10n_be_bm_monitored = True
        failing = self._create_company("Other", 'BE0400378485', l10n_be_bm_monitored=True)
        without_number = self._create_company("No VAT", l10n_be_bm_monitored=True)
        with (
            patch.object(type(self.env['ir.cron']), '_commit_progress', return_value=60.0),
            self.assertLogs('odoo.addons.l10n_be_belgian_monitor.models.res_partner', 'ERROR'),
        ):
            self.env['res.partner']._cron_l10n_be_bm_check()
        self.assertEqual(self.env['documents.document'].search_count([('partner_id', '=', self.partner.id)]), 4)
        self.assertEqual((self.partner | failing).mapped('l10n_be_bm_last_check'), [datetime(2026, 12, 8, 10)] * 2)
        self.assertFalse(without_number.l10n_be_bm_last_check)
