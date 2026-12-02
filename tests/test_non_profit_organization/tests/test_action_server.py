# Part of Odoo. See LICENSE file for full copyright and licensing details.

from lxml import html

from odoo import fields
from odoo.addons.mail.tests.common import MailCommon
from odoo.tests import HttpCase
from odoo.tools.safe_eval import safe_eval


class NonprofitActionServerTestCase(HttpCase, MailCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.donor = cls.env['res.partner'].create({
            'name': 'Donation Test Donor',
            'email': 'donor@example.com',
            'street': '1 Charity Lane',
            'city': 'Brussels',
            'x_citizen_id_number': 'DONOR-001',
        })
        today = fields.Date.today()
        cls.period = cls.env['account.fiscal.year'].search([
            ('company_id', '=', cls.env.company.id),
            ('date_from', '<=', today),
            ('date_to', '>=', today),
        ], limit=1)
        if not cls.period:
            cls.period = cls.env['account.fiscal.year'].create({
                'name': f'Donation Test {today}',
                'date_from': today,
                'date_to': today,
                'company_id': cls.env.company.id,
            })
        cls.receipt = cls.env['x_donation_receipt'].create({
            'x_donor': cls.donor.id,
            'x_donation_period': cls.period.id,
        })
        cls.report = cls.env.ref('non_profit_organization.action_report_donation_receipt')

    def _create_website_donation(self):
        donation_product = self.env.ref('website_sale.product_donation').product_variant_id
        self.start_tour(
            self.env['website'].get_client_action_url('/', True),
            'donation_snippet_edition',
            login='admin',
        )
        order_domain = [
            ('order_line.product_id', '=', donation_product.id),
        ]
        previous_order_ids = self.env['sale.order'].search(order_domain).ids
        self.start_tour(
            '/',
            'nonprofit_website_donation_checkout',
        )
        order = self.env['sale.order'].search(
            order_domain + [('id', 'not in', previous_order_ids)],
            order='id desc',
            limit=1,
        )
        self.assertTrue(order, 'The website donation tour should create a sale order.')
        transactions = order.transaction_ids.filtered(lambda tx: tx.state == 'done')
        self.assertEqual(len(transactions), 1,
            'The website checkout should complete exactly one successful payment transaction.',
        )
        invoices = transactions.invoice_ids
        self.assertEqual(len(invoices), 1,
            'The successful website donation should generate invoice.',
        )
        return invoices

    def test_website_donation_payment_creates_invoice_in_donations_journal(self):
        invoice = self._create_website_donation()
        self.assertTrue(invoice, 'The website donation should generate an invoice.')
        self.assertEqual(invoice.move_type, 'out_invoice', 'The invoice should be of type out_invoice.')
        self.assertEqual(
            invoice.journal_id,
            self.env.ref('non_profit_organization.account_journal_donations'),
            'A paid website donation should be invoiced in the Donations journal.',
        )

    def test_website_donation_is_captured_in_donor_receipt(self):
        invoice = self._create_website_donation()
        invoice.write({'payment_reference': 'WEBSITE-DONATION-RECEIPT-001'})

        receipt = self.env['x_donation_receipt'].create({
            'x_donor': invoice.partner_id.id,
            'x_donation_period': self.period.id,
        })
        self.assertEqual(receipt.x_donor, invoice.partner_id, 'The donation receipt should be associated with the correct donor.')
        self.assertTrue(receipt.x_donation_receipt_no, 'The donation receipt should have a generated receipt number.')

        report_html = self.env['ir.actions.report']._render_qweb_html(self.report.id, receipt.ids)[0]
        report_doc = html.fromstring(report_html)
        donor_names = report_doc.xpath("//address//span[@itemprop='name']/text()")
        self.assertIn(invoice.partner_id.name, donor_names, 'The donation receipt should display the correct donor name.')

        donation_rows = report_doc.xpath(
            "//table[contains(@class, 'table-sm')]/tbody/tr"
            "[normalize-space(string(td[2]))='WEBSITE-DONATION-RECEIPT-001']"
        )
        self.assertTrue(donation_rows, 'The receipt report should contain a row for the donation.')
        amount = donation_rows[0].xpath("string(td[3])")
        self.assertIn(str(invoice.amount_total), amount, 'The donation amount should be correct.')

    def test_receipt_report_prints_creating_users_signature(self):
        signature = (
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1Pe'
            'AAAADUlEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC'
        )
        self.receipt.create_uid.x_report_signature = signature
        report_html = self.env['ir.actions.report']._render_qweb_html(self.report.id, self.receipt.ids)[0]
        report_html = report_html.decode() if isinstance(report_html, bytes) else report_html
        self.assertIn(signature, report_html, 'The receipt report should display the creating user’s signature.')

    def test_receipt_list_action_sends_email_with_donation_receipt_template(self):
        receipt = self.receipt
        action = self.env.ref('non_profit_organization.action_donation_receipt_mass_mail')
        template = self.env.ref('non_profit_organization.email_template_donation_receipt')
        action_values = action._get_action_dict()
        action_context = safe_eval(action_values['context'] or '{}')

        composer = self.env['mail.compose.message'].with_context(
            **action_context,
            active_model=receipt._name,
            active_ids=receipt.ids,
            active_id=receipt.id,
        ).create({'template_id': template.id})
        self.assertEqual(composer.composition_mode, 'mass_mail', 'The email composer should use mass-mail mode.')
        self.assertEqual(composer.template_id, template, 'The email composer should use the selected donation receipt template.')

        with self.mock_mail_gateway():
            composer.action_send_mail()
            mails = self._new_mails

        self.assertEqual(len(mails), 1, 'Sending donation receipt should generate email.')
        self.assertIn(receipt.x_donation_receipt_no, mails.subject,
            'The donation receipt email subject should include the receipt number.'
        )
        receipt_report_attachments = mails.attachment_ids.filtered(
            lambda attachment: attachment.name.startswith(
                f'Donation Receipt - {receipt.x_donation_receipt_no}.'
            )
        )
        self.assertTrue(
            receipt_report_attachments,
            'The donation receipt email template should attach the receipt report.',
        )
        self.assertIn(
            self.donor,
            mails.recipient_ids,
            'The donation receipt email should be addressed to the selected donor.',
        )
