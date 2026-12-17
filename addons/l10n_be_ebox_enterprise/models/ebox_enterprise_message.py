# Part of Odoo. See LICENSE file for full copyright and licensing details.

import logging
import re
from datetime import datetime, time, timedelta
from decimal import Decimal
from enum import StrEnum

import requests
from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError

from ..const import EBOX_TIMEOUT
from ..tools import ebox_date, ebox_localized

_logger = logging.getLogger(__name__)

EBOX_SOURCE_TAG = "e-Box Enterprise"


class EboxEnterpriseDocumentType(StrEnum):
    AER_ISOC = 'AER_ISOC'  # Tax assessment notice (ISOC or IPM, see domain)
    VAT_NOTICE = 'VAT_NOTICE'  # VAT payment / special account notice
    REGIONAL_TAX = 'REGIONAL_TAX'  # Regional / property tax notice (Bruxelles Fiscalité, Vlabel...)
    PFORM676 = 'PFORM676'  # Non-filing reminder
    ADMIN_FINE = 'ADMIN_FINE'  # Administrative fine
    TAX_INCREASE = 'TAX_INCREASE'  # Tax increase
    AUDIT_NOTICE = 'AUDIT_NOTICE'  # Request for information / tax audit notice
    ONSS_NOTICE = 'ONSS_NOTICE'  # Social security notice (ONSS / RSZ)
    UNCLASSIFIED = 'UNCLASSIFIED'  # Other official e-Box notice
    INFORMATIVE = 'INFORMATIVE'  # Informative / zero-balance administrative notice: documents only


class EboxEnterpriseDomain(StrEnum):
    ISOC = 'ISOC'
    IPM = 'IPM'
    VAT = 'VAT'
    FINPROF = 'FINPROF'
    REGIONAL = 'REGIONAL'
    ONSS = 'ONSS'
    OTHER = 'OTHER'


DT = EboxEnterpriseDocumentType
DOM = EboxEnterpriseDomain
DOC_TYPE_SELECTION = [
    (DT.AER_ISOC, "Tax assessment notice"),
    (DT.VAT_NOTICE, "VAT notice"),
    (DT.REGIONAL_TAX, "Regional tax notice"),
    (DT.PFORM676, "Non-filing reminder"),
    (DT.ADMIN_FINE, "Administrative fine"),
    (DT.TAX_INCREASE, "Tax increase"),
    (DT.AUDIT_NOTICE, "Audit notice"),
    (DT.ONSS_NOTICE, "ONSS notice"),
    (DT.UNCLASSIFIED, "Unclassified"),
    (DT.INFORMATIVE, "Informative"),
]
DOMAIN_SELECTION = [
    (DOM.ISOC, "Corporate tax (ISOC)"),
    (DOM.IPM, "Legal entities tax (IPM)"),
    (DOM.VAT, "VAT"),
    (DOM.FINPROF, "Tax return filing"),
    (DOM.REGIONAL, "Regional tax"),
    (DOM.ONSS, "Social security (ONSS)"),
    (DOM.OTHER, "Other"),
]
SPF_FINANCES = ('spf finances', 'fod financiën', 'fod financien')

# Classification on the BOSA envelope metadata, first match wins.
#   senders: lowercase substrings of the sender organization name (FR or NL); absent = any sender
#   message_type_ids: e-Box messageTypeId values (GET /refData/messageTypes); a match is enough
#   keywords: lowercase FR/NL substrings searched in the subject; absent = any subject
# A message with payment data whose total amount is 0 is always INFORMATIVE (zero-balance notice).
# TODO: fill message_type_ids with the real e-Box message types and refine the keywords.
EBOX_CLASSIFICATION_RULES = [
    {'doc_type': DT.INFORMATIVE, 'domain': DOM.OTHER,
     'keywords': ('à titre informatif', 'pour information', 'ter informatie', 'ter info')},
    {'doc_type': DT.PFORM676, 'domain': DOM.FINPROF, 'senders': SPF_FINANCES,
     'keywords': ('676', 'non-dépôt', 'rappel de dépôt', 'niet-indiening', 'herinnering')},
    {'doc_type': DT.TAX_INCREASE, 'domain': DOM.OTHER, 'senders': SPF_FINANCES,
     'keywords': ('accroissement', 'belastingverhoging')},
    {'doc_type': DT.ADMIN_FINE, 'domain': DOM.OTHER, 'senders': SPF_FINANCES,
     'keywords': ('amende', 'boete')},
    {'doc_type': DT.AUDIT_NOTICE, 'domain': DOM.OTHER, 'senders': SPF_FINANCES,
     'keywords': ('demande de renseignements', 'contrôle', 'vraag om inlichtingen', 'controle')},
    {'doc_type': DT.AER_ISOC, 'domain': DOM.IPM, 'senders': SPF_FINANCES,
     'keywords': ('personnes morales', 'rechtspersonenbelasting')},
    {'doc_type': DT.AER_ISOC, 'domain': DOM.ISOC, 'senders': SPF_FINANCES,
     'keywords': ('avertissement-extrait de rôle', 'impôt des sociétés', 'aanslagbiljet', 'vennootschapsbelasting')},
    {'doc_type': DT.VAT_NOTICE, 'domain': DOM.VAT, 'senders': SPF_FINANCES,
     'keywords': ('tva', 'btw', 'compte courant', 'rekening-courant')},
    {'doc_type': DT.REGIONAL_TAX, 'domain': DOM.REGIONAL,
     'senders': ('bruxelles fiscalité', 'brussel fiscaliteit', 'vlabel', 'vlaamse belastingdienst', 'wallonie')},
    {'doc_type': DT.ONSS_NOTICE, 'domain': DOM.ONSS,
     'senders': ('onss', 'rsz', 'office national de sécurité sociale', 'rijksdienst voor sociale zekerheid')},
]
EBOX_UNCLASSIFIED_RULE = {'doc_type': DT.UNCLASSIFIED, 'domain': DOM.OTHER}
EBOX_ZERO_BALANCE_RULE = {'doc_type': DT.INFORMATIVE, 'domain': DOM.OTHER}

# Task created in the project of the partner (see _official_document_get_project), per document type (no entry = no task, documents only).
#   assignees: who should handle the task. Until the accounting firm roles (assistants, reviewers) exist,
#              every mode falls back on the project manager, see _get_task_assignees.
#              'file_manager' = assistants if defined, else the project manager
#              'team' = assistants + project manager
#              'team_reviewers' = assistants + project manager + reviewers
#   deadline: document date + business_days (company calendar, public holidays excluded) or + calendar_days;
#             with payment_due_offset, the earliest of that and payment due date - offset calendar days.
#   high_priority: task priority set to high
EBOX_TASK_TAGS = ("Legal", EBOX_SOURCE_TAG)
EBOX_TASK_MATRIX = {
    DT.AER_ISOC: {'name': "e-Box Enterprise tax assessment", 'assignees': 'file_manager',
                  'business_days': 5, 'payment_due_offset': 10},
    DT.VAT_NOTICE: {'name': "e-Box Enterprise VAT balance alert", 'assignees': 'file_manager',
                    'business_days': 3, 'payment_due_offset': 7},
    DT.REGIONAL_TAX: {'name': "e-Box Enterprise Regional tax notice", 'assignees': 'file_manager',
                      'business_days': 3, 'payment_due_offset': 7},
    DT.PFORM676: {'name': "e-Box Enterprise Non-filing reminder", 'assignees': 'team',
                  'business_days': 2, 'high_priority': True},
    DT.ADMIN_FINE: {'name': "e-Box Enterprise Administrative fine", 'assignees': 'team_reviewers',
                    'business_days': 3, 'high_priority': True},
    DT.TAX_INCREASE: {'name': "e-Box Enterprise Tax increase", 'assignees': 'team_reviewers',
                      'business_days': 3, 'high_priority': True},
    DT.AUDIT_NOTICE: {'name': "e-Box Enterprise Audit Notice", 'assignees': 'team_reviewers',
                      'calendar_days': 15, 'high_priority': True},
    DT.ONSS_NOTICE: {'name': "e-Box Enterprise ONSS notice", 'assignees': 'file_manager',
                     'business_days': 3},
    DT.UNCLASSIFIED: {'name': "e-Box Enterprise Unclassified notice", 'assignees': 'file_manager',
                      'business_days': 3},
}

EBOX_PERIOD_PATTERNS = [
    # quarter: "T1 2025", "Q1/2025", "K1-2025", "1er trimestre 2025", "1e kwartaal 2025"
    (re.compile(r'\b[TQK]([1-4])\s*[/-]?\s*(20\d{2})\b', re.IGNORECASE), lambda m: f"{m[2]}-Q{m[1]}"),
    (re.compile(r'\b([1-4])\s*(?:er|e|ème|de)?\s*(?:trimestre|kwartaal)\s*(20\d{2})\b', re.IGNORECASE), lambda m: f"{m[2]}-Q{m[1]}"),
    # month: "03/2025", "03-2025"
    (re.compile(r'\b(0[1-9]|1[0-2])\s*[/-]\s*(20\d{2})\b'), lambda m: f"{m[2]}-{m[1]}"),
    # assessment year / any year
    (re.compile(r'(?:exercice d.imposition|aanslagjaar)\s*(20\d{2})', re.IGNORECASE), lambda m: m[1]),
    (re.compile(r'\b(20\d{2})\b'), lambda m: m[1]),
]


class EboxEnterpriseMessage(models.Model):
    _name = 'l10n_be_ebox_enterprise.message'
    _description = "e-Box Enterprise Message"
    _order = 'receipt_date desc, id desc'
    _rec_name = 'subject'

    partner_id = fields.Many2one('res.partner', required=True, index=True, ondelete='cascade')
    ebox_message_id = fields.Char(string="e-Box Message ID", required=True)
    registry_url = fields.Char(string="Document Provider")
    message_type_id = fields.Char(string="e-Box Message Type")
    subject = fields.Char()
    sender_name = fields.Char(string="Sender Institution")
    receipt_date = fields.Date()
    state = fields.Selection(
        selection=[
            ('new', "To Process"),
            ('done', "Processed"),
            ('error', "Error"),
        ],
        default='new',
        required=True,
        readonly=True,
        copy=False,
        index=True,
        help="To Process: captured, its sender, payment data, task and documents are still to be fetched.\n"
             "Error: processing failed, it is retried at the next sync.",
    )
    error_message = fields.Text(readonly=True, copy=False)
    # Classified once processed: it needs the sender name and payment data fetched by _process.
    doc_type = fields.Selection(
        selection=DOC_TYPE_SELECTION, string="Document Type",
        compute='_compute_classification', store=True, readonly=True)
    domain = fields.Selection(
        selection=DOMAIN_SELECTION,
        compute='_compute_classification', store=True, readonly=True)
    period = fields.Char(
        string="Year / Period",
        compute='_compute_period', store=True, readonly=True)
    payload = fields.Json(string="e-Box Data", help="The message as returned by the e-Box REST API v3 (Message schema).")
    payment_data = fields.Json(help="The PaymentData of the message ({totalAmount, dueDate, iban, ...}), if any.")
    task_id = fields.Many2one('project.task', index='btree_not_null', ondelete='set null')
    document_ids = fields.Many2many('documents.document', string="Documents")
    has_main_content = fields.Boolean(compute='_compute_has_main_content')
    main_content_downloaded = fields.Boolean(
        copy=False,
        readonly=True,
        help="The main content was downloaded from Odoo, which marked the message as read in e-Box.",
    )

    _ebox_message_uniq = models.Constraint(
        'UNIQUE(partner_id, ebox_message_id)',
        "This e-Box message has already been captured for this partner.",
    )

    # -------------------------------------------------------------------------
    # PROCESSING
    # -------------------------------------------------------------------------

    @api.model
    def _create_from_ebox_items(self, partner, items):
        """ Capture the e-Box messages of a client that were not captured yet."""
        captured_ids = set(self.search([
            ('partner_id', '=', partner.id),
            ('ebox_message_id', 'in', [item['messageId'] for _registry_url, item in items]),
        ]).mapped('ebox_message_id'))
        lang = (partner.lang or self.env.lang or 'fr')[:2]
        # sudo: users can only read messages, which hold the URL the e-Box token is sent to;
        # they are only created here, from the e-Box API data.
        return self.sudo().create([{
            'partner_id': partner.id,
            'ebox_message_id': item['messageId'],
            'registry_url': registry_url,
            'message_type_id': item.get('messageTypeId'),
            'subject': ebox_localized(item.get('subject'), lang),
            'receipt_date': ebox_date(item.get('receiptDate')) or fields.Date.context_today(self),
            'payload': item,
        } for registry_url, item in items if item['messageId'] not in captured_ids]).sudo(False)

    def _process(self, headers):
        """ Process captured messages, each on its own;
             e-Box flags a message as read as soon as its main content is downloaded
             so it is never downloaded.
        """
        sender_names = {}  # (registry_url, sender enterprise number) -> name
        projects = {}  # partner -> project
        for message in self:
            if message.partner_id not in projects:
                projects[message.partner_id] = message.partner_id._official_document_get_project()
            try:
                with self.env.cr.savepoint():
                    message._process_one(headers, projects[message.partner_id], sender_names)
            except Exception as e:
                _logger.exception("e-Box Enterprise: processing message %s of partner %s failed", message.ebox_message_id, message.partner_id.id)
                # sudo: users can only read messages, see _create_from_ebox_items
                message.sudo().write({'state': 'error', 'error_message': str(e) or repr(e)})
        return self.filtered(lambda message: message.state == 'done')

    def _process_one(self, headers, project, sender_names):
        self.ensure_one()
        sender_key = (self.registry_url, (self.payload.get('sender') or {}).get('enterpriseNumber'))
        if sender_key not in sender_names:
            sender_names[sender_key] = self._get_sender_name(*sender_key, headers)
        # sudo: users can only read messages, see _create_from_ebox_items. The task and documents
        # are still created with the user's rights.
        message_sudo = self.sudo()
        message_sudo.write({
            'sender_name': sender_names[sender_key],
            'payment_data': self._get_payment_data(headers),
            'state': 'done',
            'error_message': False,
        })
        message_sudo.task_id = self._create_task(project)
        message_sudo.document_ids = self._create_documents(headers)

    def action_retry(self):
        for partner, messages in self.filtered(lambda message: message.state == 'error').grouped('partner_id').items():
            messages._process(partner._ebox_enterprise_get_request_headers())
        return True

    @api.depends('state', 'sender_name', 'payment_data', 'message_type_id', 'payload')
    def _compute_classification(self):
        for message in self:
            rule = message._classify() if message.state == 'done' else {}
            message.doc_type = rule.get('doc_type', False)
            message.domain = rule.get('domain', False)

    @api.depends('payload', 'receipt_date')
    def _compute_period(self):
        for message in self:
            message.period = message._get_period() if message.receipt_date else False

    def _get_subject_texts(self):
        self.ensure_one()
        subject = (self.payload or {}).get('subject') or {}
        return [subject.get(lang) for lang in ('fr', 'nl', 'de')]

    def _classify(self):
        self.ensure_one()
        payment_data = self.payment_data or {}
        if payment_data.get('totalAmount') is not None and Decimal(payment_data['totalAmount']) == 0:
            return EBOX_ZERO_BALANCE_RULE
        sender = (self.sender_name or '').lower()
        subject = ' '.join(filter(None, self._get_subject_texts())).lower()
        for rule in EBOX_CLASSIFICATION_RULES:
            if rule.get('senders') and not any(name in sender for name in rule['senders']):
                continue
            if self.message_type_id in rule.get('message_type_ids', ()):
                return rule
            if not rule.get('keywords') or any(keyword in subject for keyword in rule['keywords']):
                return rule
        return EBOX_UNCLASSIFIED_RULE

    def _get_period(self):
        self.ensure_one()
        texts = self._get_subject_texts()
        texts += [str(data.get('value', '')) for data in (self.payload or {}).get('businessDataList') or []]
        for text in filter(None, texts):
            for pattern, formatter in EBOX_PERIOD_PATTERNS:
                if match := pattern.search(text):
                    return formatter(match)
        return str(self.receipt_date.year)

    # -------------------------------------------------------------------------
    # E-BOX API
    # -------------------------------------------------------------------------

    @api.model
    def _get_sender_name(self, registry_url, sender_enterprise_number, headers):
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
        return ebox_localized(response.json().get('name'), 'fr') or sender_enterprise_number

    def _get_payment_data(self, headers):
        """ :return: the PaymentData of the message, or {} (the endpoint is optional) """
        self.ensure_one()
        if not self.payload.get('hasPaymentData'):
            return {}
        response = requests.get(
            f"{self.registry_url}/ebox/messages/{self.ebox_message_id}/paymentData",
            headers=headers,
            timeout=EBOX_TIMEOUT,
        )
        if not response.ok:
            _logger.warning("e-Box payment data unavailable for message %s (%s)", self.ebox_message_id, response.status_code)
            return {}
        return response.json()

    def _download_attachment(self, attachment, headers):
        self.ensure_one()
        response = requests.get(
            f"{self.registry_url}/ebox/messages/{self.ebox_message_id}/attachments/{attachment['attachmentId']}/content",
            headers={**headers, 'Accept': 'application/octet-stream'},
            timeout=EBOX_TIMEOUT,
        )
        response.raise_for_status()
        return response.content

    # -------------------------------------------------------------------------
    # DOCUMENTS
    # -------------------------------------------------------------------------

    @api.depends('payload')
    def _compute_has_main_content(self):
        for message in self:
            message.has_main_content = bool(message._get_pdf_attachments(main_content=True))

    def action_download_main_content(self):
        """ Download the main content PDF into the client's e-Box folder, on user request only:
        e-Box marks the message as read as soon as its main content is downloaded.
        """
        self.ensure_one()
        if not self.has_main_content:
            raise UserError(self.env._("This e-Box message has no main content PDF to download."))
        headers = self.partner_id._ebox_enterprise_get_request_headers()
        documents = self._create_documents(headers, main_content=True)
        # sudo: users can only read messages, see _create_from_ebox_items
        self.sudo().write({
            'document_ids': [fields.Command.link(document.id) for document in documents],
            'main_content_downloaded': True,
        })
        if self.task_id:
            self.task_id.message_post(
                body=self.env._("Main document downloaded from e-Box Enterprise. The message is now marked as read in e-Box."),
                attachment_ids=documents.attachment_id.ids,
            )
        return True

    def _get_pdf_attachments(self, main_content=False):
        """
        Returns:
            the PDF attachments of the message: its main content, or its annexes """
        self.ensure_one()
        return [
            attachment for attachment in (self.payload or {}).get('attachments') or []
            if attachment.get('mediaType') == 'application/pdf' and bool(attachment.get('isMainContent')) == main_content
        ]

    def _create_documents(self, headers, main_content=False):
        self.ensure_one()
        pdf_attachments = self._get_pdf_attachments(main_content=main_content)
        if not pdf_attachments:
            return self.env['documents.document']
        folder = self.partner_id._ebox_enterprise_get_client_folder()
        tags = self._get_or_create_document_tags([
            EBOX_SOURCE_TAG, self.sender_name, self.doc_type, self.domain, self.period,
        ])
        base_name = f"{self.receipt_date.isoformat()} - {EBOX_SOURCE_TAG} - {self.doc_type} - {self.period}"
        if main_content:
            base_name += f" - {self.env._('Main')}"
        return self.env['documents.document'].create([{
            'name': f"{base_name}{f' ({index})' if index > 1 else ''}.pdf",
            'raw': self._download_attachment(attachment, headers),
            'folder_id': folder.id,
            'partner_id': self.partner_id.commercial_partner_id.id,
            'tag_ids': tags.ids,
            'description': attachment.get('fileName'),
            **({'res_model': 'project.task', 'res_id': self.task_id.id} if self.task_id else {}),
        } for index, attachment in enumerate(pdf_attachments, start=1)])

    # -------------------------------------------------------------------------
    # TASKS
    # -------------------------------------------------------------------------

    def _create_task(self, project):
        self.ensure_one()
        task_config = EBOX_TASK_MATRIX.get(self.doc_type)
        if not task_config:
            return self.env['project.task']
        if not project:
            _logger.warning("Partner %s has no project: no task created for e-Box message %s", self.partner_id.id, self.ebox_message_id)
            return self.env['project.task']
        payment_data = self.payment_data or {}
        details = [
            (self.env._("Sender"), self.sender_name),
            (self.env._("Document date"), self.receipt_date.isoformat()),
            (self.env._("Document type"), self.doc_type),
            (self.env._("Domain"), self.domain),
            (self.env._("Year / Period"), self.period),
            (self.env._("Amount"), payment_data.get('totalAmount') or "-"),
            (self.env._("Payment due date"), (payment_data.get('dueDate') or "-")[:10]),
        ]
        return self.env['project.task'].create({
            'name': f"{task_config['name']} - {self.period}",
            'project_id': project.id,
            'partner_id': self.partner_id.commercial_partner_id.id,
            'user_ids': self._get_task_assignees(project, task_config['assignees']).ids,
            'priority': '2' if task_config.get('high_priority') else '0',
            'tag_ids': self._get_or_create_project_tags(EBOX_TASK_TAGS).ids,
            'date_deadline': datetime.combine(self._get_task_deadline(task_config), time(12, 0)),
            'description': Markup("<p><b>%s</b></p><ul>%s</ul>") % (
                self.subject or "",
                Markup().join(Markup("<li>%s: %s</li>") % detail for detail in details),
            ),
        })

    @api.model
    def _get_task_assignees(self, project, assignees):
        """ :param assignees: the assignees mode of EBOX_TASK_MATRIX
        :return: the internal users to assign
        """
        # TODO: assign the accounting firm roles (assistants, reviewers) per mode once they exist.
        return project.user_id.filtered(lambda u: not u.share)

    def _get_task_deadline(self, task_config):
        self.ensure_one()
        if task_config.get('business_days'):
            deadline = self._get_date_after_business_days(self.receipt_date, task_config['business_days'])
        else:
            deadline = self.receipt_date + timedelta(days=task_config.get('calendar_days', 0))
        due_date = ebox_date((self.payment_data or {}).get('dueDate'))
        if task_config.get('payment_due_offset') and due_date:
            deadline = min(deadline, due_date - timedelta(days=task_config['payment_due_offset']))
        return deadline

    # -------------------------------------------------------------------------
    # UTIL
    # -------------------------------------------------------------------------

    @api.model
    def _get_or_create_project_tags(self, names):
        names = list(dict.fromkeys(filter(None, names)))
        existing = self.env['project.tags'].search([('name', 'in', names)])
        missing = set(names) - set(existing.mapped('name'))
        return existing | self.env['project.tags'].create([{'name': name} for name in names if name in missing])

    @api.model
    def _get_or_create_document_tags(self, names):
        names = list(dict.fromkeys(filter(None, (name.strip() for name in names if name))))
        existing = self.env['documents.tag'].search([('name', 'in', names)])
        missing = set(names) - set(existing.mapped('name'))
        # Only documents managers can create tags, but every user syncing must be able to tag the e-Box documents.
        created = self.env['documents.tag'].sudo().create([{'name': name} for name in names if name in missing])
        return existing | created.sudo(False)

    @api.model
    def _get_date_after_business_days(self, start_date, days):
        if calendar := self.env.company.resource_calendar_id:
            end = calendar.plan_days(days, datetime.combine(start_date + timedelta(days=1), time.min), compute_leaves=True)
            if end:
                return end.date()
        current = start_date
        while days > 0:
            current += timedelta(days=1)
            if current.weekday() < 5:
                days -= 1
        return current
