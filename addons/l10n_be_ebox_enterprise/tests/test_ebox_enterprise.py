# Part of Odoo. See LICENSE file for full copyright and licensing details.

import hashlib
import io
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock, patch

import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from requests import RequestException

from odoo.exceptions import AccessError, RedirectWarning, UserError
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools import BinaryBytes
from odoo.tools.pdf import PdfFileWriter

from odoo.addons.l10n_be_ebox_enterprise.const import EBOX_TOKEN_URL
from odoo.addons.l10n_be_ebox_enterprise.models import res_company as ebox_res_company
from odoo.addons.l10n_be_ebox_enterprise.tools import ebox_localized

REQUESTS_PATH = 'odoo.addons.l10n_be_ebox_enterprise.models.res_partner.requests'
COMPANY_REQUESTS_PATH = 'odoo.addons.l10n_be_ebox_enterprise.models.res_company.requests'
MESSAGE_REQUESTS_PATH = 'odoo.addons.l10n_be_ebox_enterprise.models.ebox_enterprise_message.requests'
PARTNER_LOGGER = 'odoo.addons.l10n_be_ebox_enterprise.models.res_partner'
MESSAGE_LOGGER = 'odoo.addons.l10n_be_ebox_enterprise.models.ebox_enterprise_message'
TASK_LOGGER = 'odoo.addons.l10n_be_ebox_enterprise.models.project_task'
REGISTRY_URL = 'https://provider.test/REST/ebox/enterprise/v3'
SPF_FINANCES_NUMBER = '0308357159'
SENDER_NAMES = {SPF_FINANCES_NUMBER: "SPF Finances"}


def _pdf(title):
    writer = PdfFileWriter()
    writer.add_blank_page(width=100, height=100)
    writer.add_metadata({'/Title': title})
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


def _download(message, attachment, headers):
    return _pdf(attachment['attachmentId'])


def _download_failing_for(message_id):
    def download(message, attachment, headers):
        if message.ebox_message_id == message_id:
            raise RequestException("e-Box down")
        return _download(message, attachment, headers)
    return download


def _response(json_data=None, status=200, content=b''):
    response = MagicMock(ok=status < 400, status_code=status, content=content)
    response.json.return_value = json_data or {}
    return response


@tagged('post_install', '-at_install')
class TestEboxEnterprise(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.manager = new_test_user(cls.env, login='ebox_manager', groups='project.group_project_manager')
        cls.client = cls.env['res.partner'].create({
            'name': "Ebox Client SRL",
            'is_company': True,
            'country_id': cls.env.ref('base.be').id,
            'vat': 'BE0477472701',
            'lang': 'fr_FR',
        })
        # the e-Box tasks go to the project of the client
        cls.project = cls.env['project.project'].create({
            'name': "Ebox Client SRL",
            'partner_id': cls.client.id,
            'user_id': cls.manager.id,
        })

    def setUp(self):
        super().setUp()
        # the token cache lives in memory: don't let a token leak from one test to another
        self.addCleanup(ebox_res_company._ebox_token_cache.clear)
        ebox_res_company._ebox_token_cache.clear()

    # -------------------------------------------------------------------------
    # HELPERS
    # -------------------------------------------------------------------------

    def _message(self, message_id, subject_fr, receipt_date='2026-12-01', **kwargs):
        return {
            'messageId': message_id,
            'receiptDate': f'{receipt_date}T08:00:00Z',
            'subject': {'fr': subject_fr},
            'sender': {'enterpriseNumber': SPF_FINANCES_NUMBER},
            'hasPaymentData': False,
            'attachments': [{
                'attachmentId': f'{message_id}-main',
                'mediaType': 'application/pdf',
                'isMainContent': True,
                'fileName': f'{message_id}.pdf',
            }, {
                'attachmentId': f'{message_id}-annex',
                'mediaType': 'application/pdf',
                'isMainContent': False,
                'fileName': f'{message_id}-annex.pdf',
            }],
            **kwargs,
        }

    @contextmanager
    def _patch_ebox(self, download=_download, payment_data=None):
        """ Patch every e-Box call made while processing messages. """
        payment_data = payment_data or {}
        Partner = type(self.env['res.partner'])
        Message = type(self.env['l10n_be_ebox_enterprise.message'])
        with patch.object(Partner, '_ebox_enterprise_get_request_headers', return_value={'Authorization': 'Bearer test'}), \
             patch.object(Message, '_get_sender_name',
                          side_effect=lambda url, number, headers: SENDER_NAMES.get(number, number)), \
             patch.object(Message, '_get_payment_data', autospec=True,
                          side_effect=lambda message, headers: payment_data.get(message.ebox_message_id, {})), \
             patch.object(Message, '_download_attachment', autospec=True, side_effect=download) as download_mock:
            yield download_mock

    def _sync(self, messages, payment_data=None, download=_download):
        Partner = type(self.env['res.partner'])
        with self._patch_ebox(download, payment_data), \
             patch.object(Partner, '_ebox_enterprise_get_message_items',
                          return_value=[(REGISTRY_URL, message) for message in messages]):
            return self.client._sync_partner_documents()['ebox_enterprise']

    def _get_ebox_message(self, message_id):
        return self.env['l10n_be_ebox_enterprise.message'].search([
            ('partner_id', '=', self.client.id),
            ('ebox_message_id', '=', message_id),
        ])

    # -------------------------------------------------------------------------
    # SYNC
    # -------------------------------------------------------------------------

    def test_official_document_cbe(self):
        self.assertEqual(self.client._get_official_document_cbe(), '0477472701')
        contact = self.env['res.partner'].create({'name': "Contact", 'parent_id': self.client.id})
        self.assertFalse(contact._get_official_document_cbe(), "Only companies have a CBE number")
        no_vat = self.env['res.partner'].create({'name': "No VAT SRL", 'is_company': True})
        self.assertFalse(no_vat._get_official_document_cbe())
        self.assertEqual(no_vat._sync_partner_documents()['ebox_enterprise']['status'], 'not_processable')

    def test_sync_tax_assessment(self):
        message = self._message('m-aer', "Avertissement-extrait de rôle - impôt des sociétés - exercice d'imposition 2025")
        message['attachments'] += [
            {'attachmentId': 'm-aer-annex2', 'mediaType': 'application/pdf', 'isMainContent': False, 'fileName': 'annex2.pdf'},
            {'attachmentId': 'm-aer-xml', 'mediaType': 'application/xml', 'isMainContent': False, 'fileName': 'data.xml'},
        ]
        result = self._sync([message])
        self.assertEqual(result['status'], 'success')
        ebox_message = self._get_ebox_message('m-aer')
        self.assertEqual(result['messages'], ebox_message)
        self.assertEqual(ebox_message.payload, message, "The e-Box data is kept on the message")
        self.assertRecordValues(ebox_message, [{
            'sender_name': "SPF Finances", 'doc_type': 'AER_ISOC', 'domain': 'ISOC', 'period': '2025',
        }])

        task = ebox_message.task_id
        self.assertRecordValues(task, [{
            'name': "e-Box Enterprise tax assessment - 2025",
            'project_id': self.project.id,
            'partner_id': self.client.id,
            'user_ids': self.manager.ids,
            'date_deadline': datetime(2026, 12, 8, 12),  # Tuesday 2026-12-01 + 5 business days
        }])
        self.assertEqual(set(task.tag_ids.mapped('name')), {"Legal", "e-Box Enterprise"})
        self.assertIn("SPF Finances", task.description)

        documents = ebox_message.document_ids.sorted('id')
        self.assertEqual(
            documents.attachment_id.mapped('checksum'),
            [hashlib.sha1(_pdf(attachment_id)).hexdigest() for attachment_id in ('m-aer-annex', 'm-aer-annex2')],
            "Only the PDF annexes are downloaded: the main content would mark the message as read in e-Box",
        )
        folder = self.client.ebox_enterprise_folder_id
        self.assertRecordValues(documents, [{
            'name': name, 'description': description, 'folder_id': folder.id, 'partner_id': self.client.id,
            'res_model': 'project.task', 'res_id': task.id,
        } for name, description in [
            ("2026-12-01 - e-Box Enterprise - AER_ISOC - 2025.pdf", 'm-aer-annex.pdf'),
            ("2026-12-01 - e-Box Enterprise - AER_ISOC - 2025 (2).pdf", 'annex2.pdf'),
        ]])
        self.assertEqual(
            set(documents.tag_ids.mapped('name')),
            {"e-Box Enterprise", "SPF Finances", "AER_ISOC", "ISOC", "2025"},
        )

    def test_sync_twice_no_duplicates(self):
        messages = [
            self._message('m-1', "Avertissement-extrait de rôle - impôt des sociétés 2025"),
            self._message('m-2', "Rappel de dépôt - formulaire 676 - 2025"),
        ]
        self.assertEqual(len(self._sync(messages)['messages']), 2)
        self.assertTrue(self.client.last_ebox_enterprise_sync_date)
        tasks = self.project.task_ids

        messages.append(self._message('m-3', "Amende administrative"))
        result = self._sync(messages)
        self.assertEqual(result['messages'].mapped('ebox_message_id'), ['m-3'])
        self.assertEqual(len(self.project.task_ids - tasks), 1)
        self.assertEqual(self.env['l10n_be_ebox_enterprise.message'].search_count([('partner_id', '=', self.client.id)]), 3)

    def test_sync_fetch_failure_rolls_back(self):
        Partner = type(self.env['res.partner'])
        with patch.object(Partner, '_ebox_enterprise_get_request_headers', return_value={}), \
             patch.object(Partner, '_ebox_enterprise_get_message_items', side_effect=RequestException("e-Box down")), \
             self.assertLogs(PARTNER_LOGGER, level='ERROR'):
            result = self.client._sync_partner_documents()['ebox_enterprise']
        self.assertEqual(result['status'], 'failed')
        self.assertFalse(self.client.last_ebox_enterprise_sync_date, "The sync date is only written once the messages are captured")

    def test_sync_message_failure_isolated(self):
        """ A message whose processing fails is rolled back alone, kept in error and retried at the next sync. """
        messages = [
            self._message('m-ok', "Amende administrative 2025"),
            self._message('m-ko', "Avertissement-extrait de rôle - impôt des sociétés 2025"),
        ]
        with self.assertLogs(MESSAGE_LOGGER, level='ERROR'):
            result = self._sync(messages, download=_download_failing_for('m-ko'))
        ok, ko = self._get_ebox_message('m-ok'), self._get_ebox_message('m-ko')
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['messages'], ok)
        self.assertTrue(self.client.last_ebox_enterprise_sync_date, "The captured messages are not fetched again")
        self.assertRecordValues(ok, [{'state': 'done', 'doc_type': 'ADMIN_FINE'}])
        self.assertRecordValues(ko, [{'state': 'error', 'doc_type': False, 'task_id': False, 'sender_name': False}])
        self.assertIn("e-Box down", ko.error_message)
        self.assertFalse(ko.document_ids)
        self.assertEqual(self.project.task_ids, ok.task_id, "The task of the failed message is rolled back")

        # next sync: e-Box doesn't list them anymore (receivedAfter), the message in error is retried
        result = self._sync([])
        self.assertEqual(result['messages'], ko)
        self.assertRecordValues(ko, [{'state': 'done', 'doc_type': 'AER_ISOC', 'error_message': False}])
        self.assertTrue(ko.task_id)
        self.assertEqual(len(ok.document_ids), 1, "Processed messages are not processed again")

    def test_sync_as_user_cannot_write_messages(self):
        """ Users sync, but can't write messages: the registry URL is where the e-Box token is sent. """
        user = new_test_user(self.env, login='ebox_user', groups='project.group_project_user,base.group_partner_manager')
        self.client = self.client.with_user(user)
        with self.assertLogs(MESSAGE_LOGGER, level='ERROR'):
            self._sync([
                self._message('m-ok', "Amende administrative 2025"),
                self._message('m-ko', "Avertissement-extrait de rôle - impôt des sociétés 2025"),
            ], download=_download_failing_for('m-ko'))
        ok, ko = self._get_ebox_message('m-ok'), self._get_ebox_message('m-ko')
        self.assertRecordValues(ok | ko, [{'state': 'done'}, {'state': 'error'}])
        self.assertTrue(ok.task_id and ok.document_ids)

        ko = ko.with_user(user)
        with self.assertRaises(AccessError):
            ko.registry_url = 'https://attacker.example'
        with self.assertRaises(AccessError):
            ko.create({'partner_id': self.client.id, 'ebox_message_id': 'm-fake', 'registry_url': 'https://attacker.example'})

    def test_retry_message(self):
        with self.assertLogs(MESSAGE_LOGGER, level='ERROR'):
            self._sync([self._message('m-1', "Amende administrative 2025")], download=_download_failing_for('m-1'))
        ebox_message = self._get_ebox_message('m-1')
        self.assertEqual(ebox_message.state, 'error')
        with self._patch_ebox():
            ebox_message.action_retry()
        self.assertEqual(ebox_message.state, 'done')
        self.assertTrue(ebox_message.task_id)

    def test_global_sync_reports_failures(self):
        Partner = type(self.env['res.partner'])
        with patch.object(Partner, '_ebox_enterprise_get_request_headers', side_effect=UserError("not configured")), \
             self.assertLogs(PARTNER_LOGGER, level='ERROR'):
            result = self.client._official_document_global_sync()
        self.assertEqual(result['failed']['ebox_enterprise'], self.client)

    def test_informative_message_documents_only(self):
        messages = [
            self._message('m-info', "Courrier à titre informatif"),
            self._message('m-zero', "Avis TVA - compte courant T2 2026", hasPaymentData=True),
        ]
        self._sync(messages, payment_data={'m-zero': {'totalAmount': '0.00', 'dueDate': '2026-12-20'}})
        for message_id in ('m-info', 'm-zero'):
            ebox_message = self._get_ebox_message(message_id)
            self.assertEqual(ebox_message.doc_type, 'INFORMATIVE')
            self.assertEqual(len(ebox_message.document_ids), 1)
            self.assertFalse(ebox_message.document_ids.res_model)
        self.assertFalse(self.project.task_ids)

    def test_sync_without_project(self):
        """ No sync for a partner without project. """
        self.client.official_document_sync_enabled = True
        Partner = self.env['res.partner']
        self.assertIn(self.client, Partner.search(Partner._get_official_document_cron_domain()))
        self.project.partner_id = False
        with patch.object(type(Partner), '_sync_partner_documents') as sync_mock:
            result = self.client._official_document_global_sync()
        sync_mock.assert_not_called()
        self.assertEqual(result['no_project'], self.client)
        self.assertNotIn(self.client, Partner.search(Partner._get_official_document_cron_domain()))

    def test_retry_without_project(self):
        """ A failed message retried once the project is gone keeps its documents, without task. """
        with self.assertLogs(MESSAGE_LOGGER, level='ERROR'):
            self._sync([self._message('m-1', "Amende administrative 2025")], download=_download_failing_for('m-1'))
        self.assertEqual(self.client.official_document_project_id, self.project, "The project is kept on the partner")
        self.project.partner_id = False
        self.client.official_document_project_id = False
        ebox_message = self._get_ebox_message('m-1')
        with self._patch_ebox(), self.assertLogs(MESSAGE_LOGGER, level='WARNING'):
            ebox_message.action_retry()
        self.assertEqual(ebox_message.state, 'done')
        self.assertFalse(ebox_message.task_id)
        self.assertTrue(ebox_message.document_ids)

    def test_official_document_project(self):
        """ The project set on the partner, else its most recent project. """
        recent = self.env['project.project'].create({'name': "Recent", 'partner_id': self.client.id})
        self.assertEqual(self.client._official_document_get_project(), recent)
        self.assertEqual(self.client.official_document_project_id, recent, "The most recent project is kept on the partner")
        self.client.official_document_project_id = self.project
        self.assertEqual(self.client._official_document_get_project(), self.project)
        self._sync([self._message('m-1', "Amende administrative 2025")])
        self.assertEqual(self._get_ebox_message('m-1').task_id.project_id, self.project)

    def test_client_folder(self):
        ebox_folder = self.env.ref('l10n_be_ebox_enterprise.documents_folder_ebox_enterprise')
        folder = self.client._ebox_enterprise_get_client_folder()
        self.assertRecordValues(folder, [{
            'type': 'folder', 'name': "Ebox Client SRL", 'partner_id': self.client.id, 'folder_id': ebox_folder.id,
        }])
        self.assertEqual(self.client._ebox_enterprise_get_client_folder(), folder)

        # a folder chosen by the user is used, and replaced once trashed
        custom_folder = self.env['documents.document'].create({'type': 'folder', 'name': "Custom"})
        self.client.ebox_enterprise_folder_id = custom_folder
        self.assertEqual(self.client._ebox_enterprise_get_client_folder(), custom_folder)
        custom_folder.action_archive()
        new_folder = self.client._ebox_enterprise_get_client_folder()
        self.assertNotIn(new_folder, folder | custom_folder)
        self.assertEqual(new_folder.folder_id, ebox_folder)

        # deleted e-Box Enterprise folder: recreated in the root folder
        root_folder = self.env.ref('official_document_project.documents_folder_official_document')
        ebox_folder.sudo().unlink()
        self.assertEqual(self.client._ebox_enterprise_get_client_folder().folder_id.folder_id, root_folder)

    # -------------------------------------------------------------------------
    # MAIN CONTENT
    # -------------------------------------------------------------------------

    def test_download_main_content(self):
        self._sync([self._message('m-1', "Avertissement-extrait de rôle - impôt des sociétés 2025")])
        ebox_message = self._get_ebox_message('m-1')
        annex = ebox_message.document_ids
        with self._patch_ebox() as download:
            ebox_message.action_download_main_content()
        self.assertEqual([call.args[1]['attachmentId'] for call in download.call_args_list], ['m-1-main'])
        self.assertTrue(ebox_message.main_content_downloaded)
        self.assertRecordValues(ebox_message.document_ids - annex, [{
            'name': "2026-12-01 - e-Box Enterprise - AER_ISOC - 2025 - Main.pdf",
            'description': 'm-1.pdf',
            'res_model': 'project.task',
            'res_id': ebox_message.task_id.id,
        }])

        ebox_message.payload = {**ebox_message.payload, 'attachments': ebox_message.payload['attachments'][1:]}
        with self.assertRaises(UserError):
            ebox_message.action_download_main_content()

    def test_download_main_content_from_task(self):
        """ A message downloaded (so read in e-Box) keeps its document when another message of the task fails. """
        self._sync([
            self._message('m-1', "Avertissement-extrait de rôle - impôt des sociétés 2025"),
            self._message('m-2', "Amende administrative 2025"),
        ])
        m1, m2 = self._get_ebox_message('m-1'), self._get_ebox_message('m-2')
        task = m1.task_id
        m2.task_id = task
        task = task.with_user(self.manager)

        with self._patch_ebox(_download_failing_for('m-2')), self.assertLogs(TASK_LOGGER, level='ERROR'):
            action = task.action_ebox_enterprise_download_main_content()
        self.assertEqual(action['params']['type'], 'warning')
        self.assertTrue(m1.main_content_downloaded)
        main = m1.document_ids.filtered(lambda document: document.description == 'm-1.pdf')
        self.assertIn(main.attachment_id, task.message_ids.attachment_ids)
        self.assertFalse(m2.main_content_downloaded)
        self.assertTrue(task.ebox_enterprise_can_download_main_content, "m-2 can still be downloaded")

        # every message fails: nothing was downloaded, the user gets an error
        with self._patch_ebox(_download_failing_for('m-2')), self.assertLogs(TASK_LOGGER, level='ERROR'), \
             self.assertRaises(UserError):
            task.action_ebox_enterprise_download_main_content()

    # -------------------------------------------------------------------------
    # CLASSIFICATION
    # -------------------------------------------------------------------------

    def test_classify_message(self):
        Message = self.env['l10n_be_ebox_enterprise.message']
        cases = [
            # (subject (fr), subject (nl), sender name, payment data, expected doc type, expected domain)
            ("Courrier pour information", None, "SPF Finances", {}, 'INFORMATIVE', 'OTHER'),
            (None, "Ter informatie", "Vlabel", {}, 'INFORMATIVE', 'OTHER'),
            ("Rappel de dépôt - 676", None, "SPF Finances", {}, 'PFORM676', 'FINPROF'),
            (None, "Herinnering niet-indiening", "FOD Financiën", {}, 'PFORM676', 'FINPROF'),
            ("Accroissement d'impôt", None, "SPF Finances", {}, 'TAX_INCREASE', 'OTHER'),
            (None, "Administratieve boete", "FOD Financien", {}, 'ADMIN_FINE', 'OTHER'),
            ("Demande de renseignements", None, "SPF Finances", {}, 'AUDIT_NOTICE', 'OTHER'),
            ("Impôt des personnes morales", None, "SPF Finances", {}, 'AER_ISOC', 'IPM'),
            (None, "Aanslagbiljet vennootschapsbelasting", "FOD Financiën", {}, 'AER_ISOC', 'ISOC'),
            ("Extrait de compte courant TVA", None, "SPF Finances", {}, 'VAT_NOTICE', 'VAT'),
            ("Précompte immobilier", None, "Bruxelles Fiscalité", {}, 'REGIONAL_TAX', 'REGIONAL'),
            ("Avis de paiement", None, "Office National de Sécurité Sociale", {}, 'ONSS_NOTICE', 'ONSS'),
            # SPF Finances keywords only apply to SPF Finances
            ("Amende", None, "SPF Economie", {}, 'UNCLASSIFIED', 'OTHER'),
            ("Courrier", None, "SPF Finances", {}, 'UNCLASSIFIED', 'OTHER'),
            # zero balance overrides the classification
            ("Amende", None, "SPF Finances", {'totalAmount': '0.00'}, 'INFORMATIVE', 'OTHER'),
            ("Amende", None, "SPF Finances", {'totalAmount': '125.50'}, 'ADMIN_FINE', 'OTHER'),
        ]
        for subject_fr, subject_nl, sender_name, payment_data, doc_type, domain in cases:
            with self.subTest(subject=subject_fr or subject_nl, sender=sender_name):
                message = Message.new({
                    'payload': {'messageId': 'm', 'subject': {'fr': subject_fr, 'nl': subject_nl}},
                    'sender_name': sender_name,
                    'payment_data': payment_data,
                })
                rule = message._classify()
                self.assertEqual((rule['doc_type'], rule['domain']), (doc_type, domain))

    def test_get_period(self):
        Message = self.env['l10n_be_ebox_enterprise.message']
        cases = [
            ({'fr': "Déclaration TVA T1 2025"}, [], '2025-Q1'),
            ({'fr': "Déclaration TVA Q3/2025"}, [], '2025-Q3'),
            ({'nl': "Btw-aangifte K4-2025"}, [], '2025-Q4'),
            ({'fr': "Déclaration du 2e trimestre 2025"}, [], '2025-Q2'),
            ({'nl': "Aangifte 1e kwartaal 2025"}, [], '2025-Q1'),
            ({'fr': "Relevé 03/2025"}, [], '2025-03'),
            ({'fr': "Exercice d'imposition 2024"}, [], '2024'),
            ({'nl': "Aanslagjaar 2024"}, [], '2024'),
            ({'fr': "Avis 2023"}, [], '2023'),
            ({'fr': "Avis sans période"}, [{'key': 'period', 'value': 'T2 2024'}], '2024-Q2'),
            ({'fr': "Avis sans période"}, [{'key': 'amount', 'value': 12}], '2026'),
            ({}, [], '2026'),
        ]
        for subject, business_data, expected in cases:
            with self.subTest(subject=subject, business_data=business_data):
                message = Message.new({
                    'payload': {'subject': subject, 'businessDataList': business_data},
                    'receipt_date': date(2026, 12, 1),
                })
                self.assertEqual(message._get_period(), expected)

    def test_localized(self):
        localized = {'fr': "Bonjour", 'nl': "Hallo", 'de': "Hallo DE"}
        self.assertEqual(ebox_localized(localized, 'nl'), "Hallo")
        self.assertEqual(ebox_localized(localized, 'en'), "Bonjour", "Fallback on French")
        self.assertEqual(ebox_localized({'de': "Hallo DE"}), "Hallo DE")
        self.assertEqual(ebox_localized(None), "")

    # -------------------------------------------------------------------------
    # TASKS
    # -------------------------------------------------------------------------

    def test_task_priority_and_deadlines(self):
        messages = [
            # 5 business days (2026-12-08) vs due date - 10 days (2026-11-30): earliest wins
            self._message('m-aer', "Impôt des sociétés 2025", hasPaymentData=True),
            # due date far away: business days win (Tuesday + 3 business days)
            self._message('m-vat', "TVA compte courant T3 2026", hasPaymentData=True),
            # 15 calendar days, high priority
            self._message('m-audit', "Demande de renseignements 2024"),
            # 2 business days from a Friday, high priority
            self._message('m-676', "Rappel 676 - 2025", receipt_date='2026-12-04'),
        ]
        payment_data = {
            'm-aer': {'totalAmount': '1500.00', 'dueDate': '2026-12-10'},
            'm-vat': {'totalAmount': 320, 'dueDate': '2027-01-31T00:00:00Z'},
        }
        self._sync(messages, payment_data=payment_data)
        expected = {
            'm-aer': ("e-Box Enterprise tax assessment - 2025", '0', date(2026, 11, 30)),
            'm-vat': ("e-Box Enterprise VAT balance alert - 2026-Q3", '0', date(2026, 12, 4)),
            'm-audit': ("e-Box Enterprise Audit Notice - 2024", '2', date(2026, 12, 16)),
            'm-676': ("e-Box Enterprise Non-filing reminder - 2025", '2', date(2026, 12, 8)),
        }
        for message_id, (name, priority, deadline) in expected.items():
            with self.subTest(message_id=message_id):
                task = self._get_ebox_message(message_id).task_id
                self.assertEqual((task.name, task.priority, task.date_deadline.date()), (name, priority, deadline))
        description = self._get_ebox_message('m-aer').task_id.description
        self.assertTrue("1500.00" in description and "2026-12-10" in description)

    def test_task_assignees_never_portal(self):
        self.project.user_id = new_test_user(self.env, login='ebox_portal', groups='base.group_portal')
        self.assertFalse(self.env['l10n_be_ebox_enterprise.message']._get_task_assignees(self.project, 'team'))

    def test_add_business_days(self):
        add_business_days = self.env['l10n_be_ebox_enterprise.message']._get_date_after_business_days
        friday = date(2026, 12, 4)
        self.assertEqual(add_business_days(friday, 3), date(2026, 12, 9))

        # public holiday (company calendar global leave) is skipped
        self.env['resource.calendar.leaves'].create({
            'name': "Holiday",
            'calendar_id': self.env.company.resource_calendar_id.id,
            'date_from': '2026-12-07 00:00:00',
            'date_to': '2026-12-07 23:59:59',
            'resource_id': False,
        })
        self.assertEqual(add_business_days(friday, 1), date(2026, 12, 8))

        # weekdays fallback without company calendar
        self.env.company.resource_calendar_id = False
        self.assertEqual(add_business_days(friday, 6), date(2026, 12, 14))

    # -------------------------------------------------------------------------
    # E-BOX API
    # -------------------------------------------------------------------------

    def _set_config(self, pkcs12_password='p12-secret'):
        """ Configure the company like an admin would: client ID + ChaMan certificate uploaded as a .p12 file. """
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Odoo e-Box Test")])
        now = datetime.now(UTC)
        x509_certificate = (
            x509.CertificateBuilder()
            .subject_name(name).issuer_name(name)
            .public_key(private_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=365))
            .sign(private_key, hashes.SHA256())
        )
        certificate = self.env['certificate.certificate'].create({
            'name': "ChaMan certificate",
            'content': BinaryBytes(pkcs12.serialize_key_and_certificates(
                b'ebox', private_key, x509_certificate, None,
                serialization.BestAvailableEncryption(pkcs12_password.encode()),
            )),
            'pkcs12_password': pkcs12_password,
        })
        self.env.company.write({
            'l10n_be_ebox_enterprise_client_id': 'odoo-test-client',
            'l10n_be_ebox_enterprise_certificate_id': certificate.id,
        })
        return private_key

    def test_config_missing(self):
        with self.assertRaises(RedirectWarning):
            self.env.company._l10n_be_ebox_enterprise_get_config()
        self._set_config()
        self.env.company.l10n_be_ebox_enterprise_certificate_id.private_key_id = False
        with self.assertRaisesRegex(UserError, "no usable private key"):
            self.env.company._l10n_be_ebox_enterprise_get_config()

    def test_settings_test_connection(self):
        self._set_config()
        settings = self.env['res.config.settings'].create({})
        with patch(COMPANY_REQUESTS_PATH) as requests:
            requests.post.return_value = _response({'access_token': 'tok'})
            self.assertEqual(settings.action_l10n_be_ebox_enterprise_test_connection()['params']['type'], 'success')

            requests.RequestException = RequestException
            requests.post.return_value.raise_for_status.side_effect = RequestException("401 Unauthorized")
            with self.assertLogs('odoo.addons.l10n_be_ebox_enterprise.models.res_config_settings', level='WARNING'):
                self.assertEqual(settings.action_l10n_be_ebox_enterprise_test_connection()['params']['type'], 'danger')

    def test_access_token(self):
        """ The token is requested with a JWT signed by the certificate key, also by a non-admin user. """
        private_key = self._set_config()
        with patch(COMPANY_REQUESTS_PATH) as requests:
            requests.post.return_value = _response({'access_token': 'tok'})
            headers = self.client.with_user(self.manager)._ebox_enterprise_get_request_headers()
        self.assertEqual(headers, {
            'Authorization': 'Bearer tok',
            'Accept': 'application/json',
            'On-Behalf-Of-Enterprise-Number': '0477472701',
        })
        (url,), kwargs = requests.post.call_args
        self.assertEqual(url, EBOX_TOKEN_URL)
        data = kwargs['data']
        self.assertEqual(data['grant_type'], 'client_credentials')
        self.assertEqual(data['client_assertion_type'], 'urn:ietf:params:oauth:client-assertion-type:jwt-bearer')
        claims = jwt.decode(data['client_assertion'], private_key.public_key(), algorithms=['RS256'], audience=EBOX_TOKEN_URL)
        self.assertEqual((claims['iss'], claims['sub']), ('odoo-test-client', 'odoo-test-client'))
        self.assertEqual(claims['exp'] - claims['iat'], 60)

    def test_access_token_cache(self):
        self._set_config()
        get_token = self.env.company._l10n_be_ebox_enterprise_get_access_token
        with patch(COMPANY_REQUESTS_PATH) as requests:
            requests.post.return_value = _response({'access_token': 'tok-1', 'expires_in': 3600})
            self.assertEqual(get_token(), 'tok-1')
            requests.post.return_value = _response({'access_token': 'tok-2', 'expires_in': 30})
            self.assertEqual(get_token(), 'tok-1', "A valid token is reused")

            # expiring within the safety margin: renewed, and the new token (valid 30s only) is never reused
            key, (token, _expiration) = next(iter(ebox_res_company._ebox_token_cache.items()))
            ebox_res_company._ebox_token_cache[key] = (token, datetime.now(UTC) + timedelta(seconds=30))
            self.assertEqual(get_token(), 'tok-2')
            requests.post.return_value = _response({'access_token': 'tok-3', 'expires_in': 3600})
            self.assertEqual(get_token(), 'tok-3')
            self.assertEqual(requests.post.call_count, 3)

            # another environment needs another token
            self.env.company.l10n_be_ebox_enterprise_mode = 'prod'
            requests.post.return_value = _response({'access_token': 'tok-prod', 'expires_in': 3600})
            self.assertEqual(get_token(), 'tok-prod')

    def test_fetch_messages(self):
        self._set_config()
        registries = {'items': [
            {'endpoints': [
                {'url': 'https://p1.test/v3/', 'apiVersion': '3.1'},
                {'url': 'https://p1.test/v2', 'apiVersion': '2.0'},
            ]},
            {'endpoints': [
                {'url': 'https://p2.test/v3', 'apiVersion': '3', 'isTemporarilyDeactivated': True},
                {'url': 'https://p3.test/v3', 'apiVersion': '3', 'activationDate': '2999-01-01'},
                {'url': 'https://p4.test/v3', 'apiVersion': '3', 'deactivationDate': '2000-01-01'},
                {'url': 'https://p5.test/v3', 'apiVersion': '3', 'activationDate': '2000-01-01', 'deactivationDate': '2999-01-01'},
            ]},
        ]}
        p1_pages = {
            1: {'items': [{'messageId': f'p1-{i}'} for i in range(100)], 'totalItems': 150},
            2: {'items': [{'messageId': f'p1-{i}'} for i in range(100, 150)], 'totalItems': 150},
        }

        def get(url, headers=None, params=None, timeout=None):
            if 'documentProviderRegistry' in url:
                return _response(registries)
            if url == 'https://p1.test/v3/ebox/messages':
                return _response(p1_pages[params['page']])
            if url == 'https://p5.test/v3/ebox/messages':
                return _response({'items': [{
                    'messageId': 'p5-1', 'messageTypeId': 'TAX_NOTICE', 'receiptDate': '2026-11-20T10:00:00Z',
                    'subject': {'fr': "Avis", 'nl': "Bericht"},
                }], 'totalItems': 1})
            raise AssertionError(f"Unexpected call to {url}")

        def message_calls(requests):
            return [call for call in requests.get.call_args_list if call.args[0].endswith('/ebox/messages')]

        headers = {'Authorization': 'Bearer tok', 'Accept': 'application/json', 'On-Behalf-Of-Enterprise-Number': '0477472701'}
        with patch(REQUESTS_PATH) as requests, patch(COMPANY_REQUESTS_PATH, requests):
            requests.get.side_effect = get
            messages = self.client._ebox_enterprise_fetch_messages(headers)
        self.assertEqual(len(messages), 151)
        self.assertEqual(messages.filtered(lambda m: m.ebox_message_id == 'p1-0').registry_url, 'https://p1.test/v3')
        self.assertRecordValues(messages.filtered(lambda m: m.ebox_message_id == 'p5-1'), [{
            'partner_id': self.client.id,
            'registry_url': 'https://p5.test/v3',
            'message_type_id': 'TAX_NOTICE',
            'receipt_date': date(2026, 11, 20),
            'subject': "Avis",
            'doc_type': False,
        }])
        calls = message_calls(requests)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0].kwargs['headers'], headers)
        self.assertEqual(calls[0].kwargs['params'], {'page': 1, 'pageSize': 100, 'folder': 'in'})

        # Once synced, only the messages received after the last sync are fetched
        self.client.last_ebox_enterprise_sync_date = datetime(2026, 12, 1, 8, 30)
        with patch(REQUESTS_PATH) as requests, patch(COMPANY_REQUESTS_PATH, requests):
            requests.get.side_effect = get
            self.assertFalse(self.client._ebox_enterprise_fetch_messages(headers), "Captured messages are skipped")
        self.assertEqual(message_calls(requests)[0].kwargs['params']['receivedAfter'], '2026-12-01T08:30:00Z')

    def test_sender_name_and_payment_data(self):
        headers = {'Authorization': 'Bearer tok'}
        Message = self.env['l10n_be_ebox_enterprise.message']
        with patch(MESSAGE_REQUESTS_PATH) as requests:
            requests.get.return_value = _response({'name': {'fr': "SPF Finances", 'nl': "FOD Financiën"}})
            self.assertEqual(Message._get_sender_name(REGISTRY_URL, SPF_FINANCES_NUMBER, headers), "SPF Finances")
            self.assertEqual(requests.get.call_args.args[0], f'{REGISTRY_URL}/refData/senderOrganizations/{SPF_FINANCES_NUMBER}')
            self.assertEqual(Message._get_sender_name(REGISTRY_URL, None, headers), "")
            requests.get.return_value = _response(status=404)
            with self.assertLogs(MESSAGE_LOGGER, level='WARNING'):
                self.assertEqual(Message._get_sender_name(REGISTRY_URL, '0123456789', headers), '0123456789')

        message = Message.new({'ebox_message_id': 'm-1', 'registry_url': REGISTRY_URL, 'payload': {'hasPaymentData': False}})
        with patch(MESSAGE_REQUESTS_PATH) as requests:
            self.assertEqual(message._get_payment_data(headers), {})
            requests.get.assert_not_called()

            message.payload = {'hasPaymentData': True}
            requests.get.return_value = _response({'totalAmount': '10.00'})
            self.assertEqual(message._get_payment_data(headers), {'totalAmount': '10.00'})
            self.assertEqual(requests.get.call_args.args[0], f'{REGISTRY_URL}/ebox/messages/m-1/paymentData')
            requests.get.return_value = _response(status=404)
            with self.assertLogs(MESSAGE_LOGGER, level='WARNING'):
                self.assertEqual(message._get_payment_data(headers), {})
