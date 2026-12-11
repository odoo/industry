# Part of Odoo. See LICENSE file for full copyright and licensing details.

import hashlib
import io
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock, patch

import jwt
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from requests import RequestException

from odoo.exceptions import RedirectWarning, UserError
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools import BinaryBytes
from odoo.tools.pdf import PdfFileWriter

from odoo.addons.l10n_be_ebox_enterprise.models.res_partner import EBOX_TOKEN_URL

REQUESTS_PATH = 'odoo.addons.l10n_be_ebox_enterprise.models.res_partner.requests'
MESSAGE_REQUESTS_PATH = 'odoo.addons.l10n_be_ebox_enterprise.models.ebox_enterprise_message.requests'
PARTNER_LOGGER = 'odoo.addons.l10n_be_ebox_enterprise.models.res_partner'
MESSAGE_LOGGER = 'odoo.addons.l10n_be_ebox_enterprise.models.ebox_enterprise_message'
REGISTRY_URL = 'https://provider.test/REST/ebox/enterprise/v3'
SPF_FINANCES_NUMBER = '0308357159'
ONSS_NUMBER = '0206731645'
SENDER_NAMES = {SPF_FINANCES_NUMBER: "SPF Finances", ONSS_NUMBER: "ONSS"}


def _pdf(title):
    writer = PdfFileWriter()
    writer.add_blank_page(width=100, height=100)
    writer.add_metadata({'/Title': title})
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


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
        cls.project = cls.env['project.project'].create({
            'name': "Ebox Client SRL - Contract",
            'partner_id': cls.client.id,
            'user_id': cls.manager.id,
        })

    # -------------------------------------------------------------------------
    # HELPERS
    # -------------------------------------------------------------------------

    def _message(self, message_id, subject_fr, sender=SPF_FINANCES_NUMBER, receipt_date='2026-12-01', **kwargs):
        return {
            'messageId': message_id,
            'receiptDate': f'{receipt_date}T08:00:00Z',
            'subject': {'fr': subject_fr},
            'sender': {'enterpriseNumber': sender},
            'hasPaymentData': False,
            'attachments': [{
                'attachmentId': f'{message_id}-main',
                'mediaType': 'application/pdf',
                'isMainContent': True,
                'fileName': f'{message_id}.pdf',
            }],
            **kwargs,
        }

    def _sync(self, messages, payment_data=None, partner=None):
        payment_data = payment_data or {}
        Partner = type(self.env['res.partner'])
        Message = type(self.env['l10n_be_ebox_enterprise.message'])
        with patch.object(Partner, '_ebox_enterprise_get_request_headers', return_value={'Authorization': 'Bearer test'}), \
             patch.object(Partner, '_ebox_enterprise_get_message_items',
                          return_value=[(REGISTRY_URL, message) for message in messages]), \
             patch.object(Partner, '_ebox_enterprise_get_sender_name',
                          side_effect=lambda url, number, headers: SENDER_NAMES.get(number, number)), \
             patch.object(Message, '_get_payment_data', autospec=True,
                          side_effect=lambda message, headers: payment_data.get(message.ebox_message_id, {})), \
             patch.object(Message, '_download_attachment', autospec=True,
                          side_effect=lambda message, attachment, headers: _pdf(attachment['attachmentId'])):
            return (partner or self.client)._sync_partner_documents()['ebox_enterprise']

    def _get_ebox_message(self, message_id, partner=None):
        return self.env['l10n_be_ebox_enterprise.message'].search([
            ('partner_id', '=', (partner or self.client).id),
            ('ebox_message_id', '=', message_id),
        ])

    # -------------------------------------------------------------------------
    # CBE NUMBER
    # -------------------------------------------------------------------------

    def test_official_document_cbe(self):
        self.assertEqual(self.client.official_document_cbe, '0477472701')
        contact = self.env['res.partner'].create({'name': "Contact", 'parent_id': self.client.id})
        self.assertFalse(contact.official_document_cbe, "Only companies have a CBE number")
        no_vat = self.env['res.partner'].create({'name': "No VAT SRL", 'is_company': True})
        self.assertFalse(no_vat.official_document_cbe)

    def test_sync_without_cbe_not_processable(self):
        no_vat = self.env['res.partner'].create({'name': "No VAT SRL", 'is_company': True})
        result = no_vat._sync_partner_documents()['ebox_enterprise']
        self.assertEqual(result['status'], 'not_processable')
        self.assertFalse(result['messages'])

    # -------------------------------------------------------------------------
    # FULL SYNC
    # -------------------------------------------------------------------------

    def test_sync_tax_assessment(self):
        message = self._message(
            'm-aer', "Avertissement-extrait de rôle - impôt des sociétés - exercice d'imposition 2025",
            messageTypeId='TAX_NOTICE',
        )
        message['attachments'] += [
            {'attachmentId': 'm-aer-annex', 'mediaType': 'application/pdf', 'isMainContent': False, 'fileName': 'annex.pdf'},
            {'attachmentId': 'm-aer-xml', 'mediaType': 'application/xml', 'isMainContent': False, 'fileName': 'data.xml'},
        ]
        # main content listed last: it must still be the first document
        message['attachments'].reverse()

        result = self._sync([message])
        self.assertEqual(result['status'], 'success')
        self.assertEqual(result['messages'].mapped('ebox_message_id'), ['m-aer'])

        ebox_message = self._get_ebox_message('m-aer')
        self.assertEqual(ebox_message, result['messages'])
        self.assertEqual(ebox_message.payload, message, "The e-Box data is kept on the message")
        self.assertRecordValues(ebox_message, [{
            'registry_url': REGISTRY_URL,
            'message_type_id': 'TAX_NOTICE',
            'subject': "Avertissement-extrait de rôle - impôt des sociétés - exercice d'imposition 2025",
            'sender_name': "SPF Finances",
            'receipt_date': date(2026, 12, 1),
            'doc_type': 'AER_ISOC',
            'domain': 'ISOC',
            'period': '2025',
        }])

        task = ebox_message.task_id
        self.assertRecordValues(task, [{
            'name': "e-Box Enterprise tax assessment - 2025",
            'project_id': self.project.id,
            'partner_id': self.client.id,
            'priority': '0',
        }])
        self.assertEqual(task.user_ids, self.manager)
        self.assertEqual(set(task.tag_ids.mapped('name')), {"Legal", "e-Box Enterprise"})
        # Tuesday 2026-12-01 + 5 business days
        self.assertEqual(task.date_deadline.date(), date(2026, 12, 8))
        self.assertIn("SPF Finances", task.description)

        documents = ebox_message.document_ids.sorted('id')
        self.assertEqual(len(documents), 2, "Only PDF attachments are downloaded")
        self.assertEqual(documents.mapped('name'), [
            "2026-12-01 - e-Box Enterprise - AER_ISOC - 2025.pdf",
            "2026-12-01 - e-Box Enterprise - AER_ISOC - 2025 (2).pdf",
        ])
        self.assertEqual(
            documents.attachment_id.mapped('checksum'),
            [hashlib.sha1(_pdf(attachment_id)).hexdigest() for attachment_id in ('m-aer-main', 'm-aer-annex')],
            "The main content comes first",
        )
        self.assertEqual(documents[0].description, 'm-aer.pdf')
        self.assertEqual(documents.folder_id, self.client.ebox_enterprise_folder_id)
        for document in documents:
            self.assertEqual(document.partner_id, self.client)
            self.assertEqual((document.res_model, document.res_id), ('project.task', task.id))
            self.assertEqual(
                set(document.tag_ids.mapped('name')),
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
        documents_count = self.env['documents.document'].search_count([('partner_id', '=', self.client.id), ('type', '=', 'binary')])

        messages.append(self._message('m-3', "Amende administrative"))
        result = self._sync(messages)
        self.assertEqual(result['messages'].mapped('ebox_message_id'), ['m-3'])
        self.assertEqual(len(self.project.task_ids - tasks), 1)
        self.assertEqual(
            self.env['documents.document'].search_count([('partner_id', '=', self.client.id), ('type', '=', 'binary')]),
            documents_count + 1,
        )

        result = self._sync(messages)
        self.assertEqual(result['status'], 'success')
        self.assertFalse(result['messages'])
        self.assertEqual(self.env['l10n_be_ebox_enterprise.message'].search_count([('partner_id', '=', self.client.id)]), 3)

    def test_sync_failure_rolls_back(self):
        Partner = type(self.env['res.partner'])
        Message = type(self.env['l10n_be_ebox_enterprise.message'])
        message = self._message('m-1', "Avertissement-extrait de rôle - impôt des sociétés 2025")
        with patch.object(Message, '_download_attachment', side_effect=Exception("e-Box down")), \
             patch.object(Partner, '_ebox_enterprise_get_request_headers', return_value={}), \
             patch.object(Partner, '_ebox_enterprise_get_message_items', return_value=[(REGISTRY_URL, message)]), \
             patch.object(Partner, '_ebox_enterprise_get_sender_name', return_value="SPF Finances"), \
             self.assertLogs(PARTNER_LOGGER, level='ERROR'):
            result = self.client._sync_partner_documents()['ebox_enterprise']
        self.assertEqual(result['status'], 'failed')
        self.assertFalse(self._get_ebox_message('m-1'))
        self.assertFalse(self.client.last_ebox_enterprise_sync_date, "The sync date is only written on success")
        self.assertFalse(self.project.task_ids, "The task created before the failure is rolled back")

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
        result = self._sync(messages, payment_data={'m-zero': {'totalAmount': '0.00', 'dueDate': '2026-12-20'}})
        self.assertEqual(len(result['messages']), 2)
        for message_id in ('m-info', 'm-zero'):
            ebox_message = self._get_ebox_message(message_id)
            self.assertEqual(ebox_message.doc_type, 'INFORMATIVE')
            self.assertFalse(ebox_message.task_id)
            self.assertEqual(len(ebox_message.document_ids), 1)
            self.assertNotEqual(ebox_message.document_ids.res_model, 'project.task')
        self.assertEqual(self._get_ebox_message('m-zero').period, '2026-Q2')
        self.assertFalse(self.project.task_ids)

    def test_sync_without_project(self):
        client = self.env['res.partner'].create({
            'name': "No Project SA",
            'is_company': True,
            'country_id': self.env.ref('base.be').id,
            'vat': 'BE0403019261',
        })
        with self.assertLogs(MESSAGE_LOGGER, level='WARNING'):
            result = self._sync([self._message('m-1', "Amende administrative 2025")], partner=client)
        self.assertEqual(result['status'], 'success')
        ebox_message = self._get_ebox_message('m-1', partner=client)
        self.assertEqual(ebox_message.doc_type, 'ADMIN_FINE')
        self.assertFalse(ebox_message.task_id, "No project: no task")
        self.assertEqual(ebox_message.document_ids.folder_id, client.ebox_enterprise_folder_id)

    def test_ebox_folder(self):
        root_folder = self.env.ref('official_document_project.documents_folder_official_document')
        ebox_folder = self.env.ref('l10n_be_ebox_enterprise.documents_folder_ebox_enterprise')
        self.assertEqual(ebox_folder.folder_id, root_folder)

        self.assertFalse(self.client.ebox_enterprise_folder_id)
        self._sync([self._message('m-1', "Amende administrative 2025")])
        folder = self.client.ebox_enterprise_folder_id
        self.assertRecordValues(folder, [{
            'type': 'folder', 'name': "Ebox Client SRL", 'partner_id': self.client.id, 'folder_id': ebox_folder.id,
        }])
        self.assertEqual(self._get_ebox_message('m-1').document_ids.folder_id, folder)

        # the folder is remembered, even when renamed or moved
        folder.name = "Official documents"
        self._sync([self._message('m-2', "Amende administrative 2025")])
        self.assertEqual(self._get_ebox_message('m-2').document_ids.folder_id, folder)

        # a folder chosen by the user is used
        custom_folder = self.env['documents.document'].create({'type': 'folder', 'name': "Custom"})
        self.client.ebox_enterprise_folder_id = custom_folder
        self._sync([self._message('m-3', "Amende administrative 2025")])
        self.assertEqual(self._get_ebox_message('m-3').document_ids.folder_id, custom_folder)

        # a trashed folder is replaced by a new one
        custom_folder.action_archive()
        self._sync([self._message('m-4', "Amende administrative 2025")])
        new_folder = self.client.ebox_enterprise_folder_id
        self.assertNotIn(new_folder, folder | custom_folder)
        self.assertEqual(new_folder.folder_id, ebox_folder)
        self.assertEqual(self._get_ebox_message('m-4').document_ids.folder_id, new_folder)

    def test_ebox_folder_tree_recreated(self):
        """ The Official Documents and e-Box Enterprise folders are recreated when trashed or deleted. """
        root_folder = self.env.ref('official_document_project.documents_folder_official_document')
        self._sync([self._message('m-1', "Amende administrative 2025")])
        client_folder = self.client.ebox_enterprise_folder_id

        # trashing the root folder trashes the whole tree
        root_folder.action_archive()
        self.assertFalse(client_folder.active)
        self._sync([self._message('m-2', "Amende administrative 2025")])
        new_client_folder = self.client.ebox_enterprise_folder_id
        new_ebox_folder = self.env.ref('l10n_be_ebox_enterprise.documents_folder_ebox_enterprise')
        new_root_folder = self.env.ref('official_document_project.documents_folder_official_document')
        self.assertNotEqual(new_client_folder, client_folder)
        self.assertNotEqual(new_root_folder, root_folder)
        self.assertRecordValues(new_client_folder | new_ebox_folder | new_root_folder, [
            {'name': "Ebox Client SRL", 'folder_id': new_ebox_folder.id, 'active': True},
            {'name': "e-Box Enterprise", 'folder_id': new_root_folder.id, 'active': True},
            {'name': "Official Documents", 'folder_id': False, 'active': True},
        ])

        # deleted e-Box Enterprise folder: recreated in the existing root folder
        new_ebox_folder.sudo().unlink()
        self.assertFalse(self.client.ebox_enterprise_folder_id)
        self._sync([self._message('m-3', "Amende administrative 2025")])
        self.assertEqual(self.client.ebox_enterprise_folder_id.folder_id.folder_id, new_root_folder)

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
            ("Avis", None, "", {}, 'UNCLASSIFIED', 'OTHER'),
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
        self.assertEqual(self.client._ebox_enterprise_localized(localized), "Bonjour")
        self.client.lang = 'en_US'
        self.assertEqual(self.client._ebox_enterprise_localized(localized), "Bonjour", "Fallback on French")
        self.assertEqual(self.client._ebox_enterprise_localized({'de': "Hallo DE"}), "Hallo DE")
        self.assertEqual(self.client._ebox_enterprise_localized(None), "")
        self.assertEqual(self.client._ebox_enterprise_localized(localized, lang='nl'), "Hallo", "Explicit language")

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
            self._message('m-onss', "Avis trimestriel T3 2026", sender=ONSS_NUMBER),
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
            'm-onss': ("e-Box Enterprise ONSS notice - 2026-Q3", '0', date(2026, 12, 4)),
        }
        for message_id, (name, priority, deadline) in expected.items():
            with self.subTest(message_id=message_id):
                task = self._get_ebox_message(message_id).task_id
                self.assertEqual((task.name, task.priority, task.date_deadline.date()), (name, priority, deadline))
        self.assertIn("1500.00", self._get_ebox_message('m-aer').task_id.description)
        self.assertIn("2026-12-10", self._get_ebox_message('m-aer').task_id.description)

    def test_task_assignees(self):
        portal = new_test_user(self.env, login='ebox_portal', groups='base.group_portal')
        get_assignees = self.env['l10n_be_ebox_enterprise.message']._get_task_assignees
        # without the accounting firm role fields, everything falls back on the project manager
        for mode in ('file_manager', 'team', 'team_reviewers'):
            self.assertEqual(get_assignees(self.project, mode), self.manager)

        # portal users are never assigned
        self.project.user_id = portal
        self.assertFalse(get_assignees(self.project, 'team'))

    def test_add_business_days(self):
        add_business_days = self.env['l10n_be_ebox_enterprise.message']._get_date_after_business_days
        friday = date(2026, 12, 4)
        self.assertTrue(self.env.company.resource_calendar_id)
        self.assertEqual(add_business_days(friday, 1), date(2026, 12, 7))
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
        self.assertEqual(add_business_days(friday, 1), date(2026, 12, 7))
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
            self.client._ebox_enterprise_get_config()
        self._set_config()
        self.env.company.l10n_be_ebox_enterprise_certificate_id.private_key_id = False
        with self.assertRaisesRegex(UserError, "no usable private key"):
            self.client._ebox_enterprise_get_config()

    def test_config_from_settings(self):
        private_key = self._set_config()
        self.env.company.l10n_be_ebox_enterprise_mode = 'prod'
        config = self.client._ebox_enterprise_get_config()
        self.assertEqual((config['mode'], config['client_id']), ('prod', 'odoo-test-client'))
        self.assertEqual(config['private_key'].private_numbers(), private_key.private_numbers())

    def test_settings_test_connection(self):
        self._set_config()
        settings = self.env['res.config.settings'].create({})
        self.assertEqual(settings.l10n_be_ebox_enterprise_client_id, 'odoo-test-client')
        with patch(REQUESTS_PATH) as requests:
            requests.post.return_value = _response({'access_token': 'tok'})
            action = settings.action_l10n_be_ebox_enterprise_test_connection()
        self.assertEqual(action['params']['type'], 'success')

        with patch(REQUESTS_PATH) as requests:
            requests.RequestException = RequestException
            requests.post.return_value = _response(status=401)
            requests.post.return_value.raise_for_status.side_effect = RequestException("401 Unauthorized")
            with self.assertLogs('odoo.addons.l10n_be_ebox_enterprise.models.res_config_settings', level='WARNING'):
                action = settings.action_l10n_be_ebox_enterprise_test_connection()
        self.assertEqual(action['params']['type'], 'danger')

    def test_access_token(self):
        private_key = self._set_config()
        with patch(REQUESTS_PATH) as requests:
            requests.post.return_value = _response({'access_token': 'tok'})
            headers = self.client._ebox_enterprise_get_request_headers()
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

        headers = {'Authorization': 'Bearer tok', 'Accept': 'application/json', 'On-Behalf-Of-Enterprise-Number': '0477472701'}
        with patch(REQUESTS_PATH) as requests:
            requests.get.side_effect = get
            messages = self.client._ebox_enterprise_fetch_messages(headers)
        self.assertEqual(len(messages), 151)
        self.assertEqual(messages.partner_id, self.client)
        self.assertEqual(messages.filtered(lambda m: m.ebox_message_id == 'p1-0').registry_url, 'https://p1.test/v3')
        self.assertRecordValues(messages.filtered(lambda m: m.ebox_message_id == 'p5-1'), [{
            'registry_url': 'https://p5.test/v3',
            'message_type_id': 'TAX_NOTICE',
            'receipt_date': date(2026, 11, 20),
            'subject': "Avis",
            'doc_type': False,
        }])
        message_calls = [call for call in requests.get.call_args_list if call.args[0].endswith('/ebox/messages')]
        self.assertEqual(len(message_calls), 3)
        self.assertEqual(message_calls[0].kwargs['headers'], headers)
        self.assertEqual(message_calls[0].kwargs['params'], {'page': 1, 'pageSize': 100, 'folder': 'in'})

        # Once synced, only the messages received after the last sync are fetched
        self.client.last_ebox_enterprise_sync_date = datetime(2026, 12, 1, 8, 30)
        with patch(REQUESTS_PATH) as requests:
            requests.get.side_effect = get
            self.assertFalse(self.client._ebox_enterprise_fetch_messages(headers), "Captured messages are skipped")
        message_calls = [call for call in requests.get.call_args_list if call.args[0].endswith('/ebox/messages')]
        self.assertEqual(
            message_calls[0].kwargs['params'],
            {'page': 1, 'pageSize': 100, 'folder': 'in', 'receivedAfter': '2026-12-01T08:30:00Z'},
        )

    def test_sender_name_and_payment_data(self):
        headers = {'Authorization': 'Bearer tok'}
        with patch(REQUESTS_PATH) as requests:
            requests.get.return_value = _response({'name': {'fr': "SPF Finances", 'nl': "FOD Financiën"}})
            self.assertEqual(self.client._ebox_enterprise_get_sender_name(REGISTRY_URL, SPF_FINANCES_NUMBER, headers), "SPF Finances")
            requests.get.assert_called_once()
            self.assertEqual(requests.get.call_args.args[0], f'{REGISTRY_URL}/refData/senderOrganizations/{SPF_FINANCES_NUMBER}')

            # the sender name does not depend on the client language (classification rules, document tags)
            requests.get.return_value = _response({'name': {'fr': "SPF Finances", 'nl': "FOD Financiën", 'de': "FÖD Finanzen"}})
            for lang in ('nl_BE', 'de_DE'):
                self.env['res.lang']._activate_lang(lang)
                self.client.lang = lang
                self.assertEqual(self.client._ebox_enterprise_get_sender_name(REGISTRY_URL, SPF_FINANCES_NUMBER, headers), "SPF Finances")
            requests.get.return_value = _response({'name': {'nl': "Vlabel"}})
            self.assertEqual(self.client._ebox_enterprise_get_sender_name(REGISTRY_URL, SPF_FINANCES_NUMBER, headers), "Vlabel")

            self.assertEqual(self.client._ebox_enterprise_get_sender_name(REGISTRY_URL, None, headers), "")

            requests.get.return_value = _response(status=404)
            with self.assertLogs(PARTNER_LOGGER, level='WARNING'):
                self.assertEqual(self.client._ebox_enterprise_get_sender_name(REGISTRY_URL, '0123456789', headers), '0123456789')

        message = self.env['l10n_be_ebox_enterprise.message'].new({
            'ebox_message_id': 'm-1', 'registry_url': REGISTRY_URL, 'payload': {'hasPaymentData': False},
        })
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
