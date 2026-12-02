# Part of Odoo. See LICENSE file for full copyright and licensing details.

from lxml import html

from odoo import fields
from odoo.addons.mail.tests.common import MailCommon
from odoo.tests import HttpCase, new_test_user
from odoo.tools.safe_eval import safe_eval


class NonprofitActionServerTestCase(HttpCase, MailCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.donor_user = new_test_user(
            cls.env,
            login='donation_donor',
            groups='base.group_portal',
            name='Donation Test Donor',
            email='donor@example.com',
        )
        cls.donor = cls.donor_user.partner_id
        cls.donor.write({
            'phone': '+32 12 34 56 78',
            'street': '1 Charity Lane',
            'city': 'Brussels',
            'zip': '1000',
            'country_id': cls.env.ref('base.be').id,
            'x_citizen_id_number': 'DONOR-001',
        })
        today = fields.Date.today()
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
        cls.donation_product = cls.env.ref('website_sale.product_donation')
        cls.report = cls.env.ref('non_profit_organization.action_report_donation_receipt')

    def _render_receipt_report(self):
        report_html = self.env['ir.actions.report']._render_qweb_html(self.report.id, self.receipt.ids)[0]
        return report_html.decode() if isinstance(report_html, bytes) else report_html

    def test_website_donation_is_invoiced_and_captured_in_donor_receipt(self):
        donation_amount = 55
        self.authenticate(self.donor_user.login, self.donor_user.login)
        self.make_jsonrpc_request('/shop/cart/add', {
            'product_template_id': self.donation_product.id,
            'product_id': self.donation_product.product_variant_id.id,
            'quantity': 1,
            'donation_amount': donation_amount,
        })
        order = self.env['sale.order'].search([('partner_id', '=', self.donor.id)])
        self.assertEqual(len(order), 1, 'The website donation should create a sale order.')

        processing_values = self.make_jsonrpc_request(f'/shop/payment/transaction/{order.id}', {
            'access_token': order._portal_ensure_token(),
            'provider_id': self.env.ref('payment.payment_provider_demo').id,
            'payment_method_id': self.env.ref('payment_demo.payment_method_demo').id,
            'token_id': None,
            'flow': 'direct',
            'tokenization_requested': False,
            'landing_route': '/shop/payment/validate',
        })
        self.make_jsonrpc_request('/payment/demo/simulate_payment', {
            'reference': processing_values['reference'],
            'simulated_state': 'done',
        })
        self.make_jsonrpc_request('/payment/process')
        status = self.make_jsonrpc_request('/payment/post_process')
        self.assertEqual(status['state'], 'done', 'The donation payment should succeed.')
        self.assertEqual(order.state, 'sale', 'The paid donation should confirm the sale order.')

        invoice = order.invoice_ids
        self.assertEqual(len(invoice), 1, 'The paid donation should create an invoice.')
        self.assertEqual(invoice.state, 'posted', 'The donation invoice should be posted.')
        self.assertEqual(invoice.amount_total, donation_amount, 'The invoice should be for the donated amount.')
        self.assertEqual(
            invoice.journal_id,
            self.env.ref('non_profit_organization.account_journal_donations'),
            'The donation invoice should be in the Donations journal.',
        )

        self.assertTrue(self.receipt.x_donation_receipt_no, 'The donation receipt should have a generated receipt number.')
        report_doc = html.fromstring(self._render_receipt_report())
        donor_names = report_doc.xpath("//address//span[@itemprop='name']/text()")
        self.assertIn(self.donor.name, donor_names, 'The donation receipt should display the correct donor name.')
        donation_rows = report_doc.xpath(
            "//table[contains(@class, 'table-sm')]/tbody/tr"
            f"[normalize-space(string(td[2]))='{invoice.payment_reference}']"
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
        self.assertIn(signature, self._render_receipt_report(), 'The receipt report should display the creating user’s signature.')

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
