# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo.fields import Command
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install')
class TestPosOrderAccount(TransactionCase):

    def setUp(self):
        super().setUp()

        self.partner = self.env['res.partner'].create({'name': 'Test Customer'})
        self.product = self.env['product.product'].create({'name': 'Test Product', 'lst_price': 100.0})
        self.account_payment_method = self.env['pos.payment.method'].create({
            'name': 'Customer Account',
            'split_transactions': True,
        })

        self.pos_config = self.env['pos.config'].create({
            'name': 'Test Shop',
            'payment_method_ids': [Command.set(self.account_payment_method.ids)],
        })

    def test_pos_order_state_flow(self):
        self.pos_config.open_ui()
        session = self.pos_config.current_session_id

        self.assertEqual(self.account_payment_method.type, 'pay_later')

        order_data = {
            'amount_paid': 100.0,
            'amount_return': 0,
            'amount_tax': 0,
            'amount_total': 100.0,
            'lines': [Command.create({
                'product_id': self.product.id,
                'qty': 1,
                'price_unit': 100.0,
                'price_subtotal': 100.0,
                'price_subtotal_incl': 100.0,
                'full_product_name': 'Test Product',
            })],
            'name': 'Order 00001-001-0001',
            'partner_id': self.partner.id,
            'payment_ids': [Command.create({
                'amount': 100.0,
                'payment_method_id': self.account_payment_method.id,
                'name': '2023-01-01 10:00:00',
            })],
            'session_id': session.id,
            'to_invoice': False,
            'uuid': '00001-001-0001',
        }
        result = self.env['pos.order'].sync_from_ui([order_data])
        order_id = result['pos.order'][0].get('id')
        pos_order = self.env['pos.order'].browse(order_id)

        self.assertEqual(pos_order.state, 'paid', "Order should be in 'Paid' state while session is open.")
        self.assertEqual(pos_order.customer_due_total, 100)
        self.assertFalse(pos_order.account_move)

        move = self.env['account.move'].with_context(default_move_type='out_invoice').create({'partner_id': self.partner.id})

        self.assertEqual(len(move.invoice_line_ids), 2, "There should be two lines in the invoice")
        self.assertEqual(move.invoice_line_ids[0].display_type, 'line_section')
        self.assertEqual(move.invoice_line_ids[0].display_name, "Customer account balance")
        self.assertEqual(move.invoice_line_ids[1].price_unit, 100)
        self.assertEqual(move.invoice_line_ids[1].x_pos_order_id, pos_order)
        move.unlink()

        session.action_pos_session_closing_control()
        self.assertEqual(pos_order.state, 'done', "Order should be in 'Done' state while session is closed.")

        move = self.env['account.move'].with_context(default_move_type='out_invoice').create({'partner_id': self.partner.id})
        self.assertEqual(len(move.invoice_line_ids), 2, "There should be two lines in the invoice")
        self.assertEqual(move.invoice_line_ids[0].display_type, 'line_section')
        self.assertEqual(move.invoice_line_ids[0].display_name, "Customer account balance")
        self.assertEqual(move.invoice_line_ids[1].price_unit, 100)
        self.assertEqual(move.invoice_line_ids[1].x_pos_order_id, pos_order)

        self.assertEqual(pos_order.customer_due_total, 100)
        self.assertFalse(pos_order.account_move)
        move.action_post()
        self.assertEqual(pos_order.customer_due_total, 0)
        self.assertEqual(pos_order.account_move, move)
        self.assertEqual(self.partner.total_due, move.amount_total, "The order should only be due through the invoice")

    def test_pos_order_partially_paid_invoiced_after_closing(self):
        bank_payment_method = self.env['pos.payment.method'].create({
            'name': 'Bank',
            'journal_id': self.env['account.journal'].search([('type', '=', 'bank'), ('company_id', '=', self.env.company.id)], limit=1).id,
            'split_transactions': True,
        })
        combined_account_payment_method = self.env['pos.payment.method'].create({
            'name': 'Customer Account (combined)',
            'split_transactions': False,
        })
        self.pos_config.payment_method_ids = [Command.link(bank_payment_method.id), Command.link(combined_account_payment_method.id)]
        self.pos_config.open_ui()
        session = self.pos_config.current_session_id

        self.env['pos.order'].sync_from_ui([{
            'amount_paid': 0,
            'amount_return': 0,
            'amount_tax': 0,
            'amount_total': 0,
            'lines': [Command.create({
                'product_id': self.pos_config.deposit_product_id.id,
                'qty': 0,
                'price_unit': 10.0,
                'price_subtotal': 0,
                'price_subtotal_incl': 0,
            })],
            'name': 'Order 00001-001-0002',
            'partner_id': self.partner.id,
            'payment_ids': [
                Command.create({
                    'amount': 10.0,
                    'payment_method_id': bank_payment_method.id,
                    'name': '2023-01-01 09:00:00',
                }),
                Command.create({
                    'amount': -10.0,
                    'payment_method_id': self.account_payment_method.id,
                    'name': '2023-01-01 09:00:00',
                }),
            ],
            'session_id': session.id,
            'to_invoice': False,
            'uuid': '00001-001-0002',
        }])
        result = self.env['pos.order'].sync_from_ui([{
            'amount_paid': 100.0,
            'amount_return': 0,
            'amount_tax': 0,
            'amount_total': 100.0,
            'lines': [Command.create({
                'product_id': self.product.id,
                'qty': 1,
                'price_unit': 100.0,
                'price_subtotal': 100.0,
                'price_subtotal_incl': 100.0,
                'full_product_name': 'Test Product',
            })],
            'name': 'Order 00001-001-0001',
            'partner_id': self.partner.id,
            'payment_ids': [
                Command.create({
                    'amount': 20.0,
                    'payment_method_id': bank_payment_method.id,
                    'name': '2023-01-01 10:00:00',
                }),
                Command.create({
                    'amount': 50.0,
                    'payment_method_id': self.account_payment_method.id,
                    'name': '2023-01-01 10:00:00',
                }),
                Command.create({
                    'amount': 30.0,
                    'payment_method_id': combined_account_payment_method.id,
                    'name': '2023-01-01 10:00:00',
                }),
            ],
            'session_id': session.id,
            'to_invoice': False,
            'uuid': '00001-001-0001',
        }])
        session.action_pos_session_closing_control()

        self.pos_config.open_ui()
        settle_session = self.pos_config.current_session_id
        self.env['pos.order'].sync_from_ui([{
            'amount_paid': 0,
            'amount_return': 0,
            'amount_tax': 0,
            'amount_total': 0,
            'lines': [Command.create({
                'product_id': self.pos_config.settle_due_product_id.id,
                'qty': 0,
                'price_unit': 20.0,
                'price_subtotal': 0,
                'price_subtotal_incl': 0,
                'settled_order_id': result['pos.order'][0]['id'],
            })],
            'name': 'Order 00002-001-0001',
            'partner_id': self.partner.id,
            'payment_ids': [
                Command.create({
                    'amount': 20.0,
                    'payment_method_id': bank_payment_method.id,
                    'name': '2023-01-02 10:00:00',
                }),
                Command.create({
                    'amount': -20.0,
                    'payment_method_id': self.account_payment_method.id,
                    'name': '2023-01-02 10:00:00',
                }),
            ],
            'session_id': settle_session.id,
            'to_invoice': False,
            'uuid': '00002-001-0001',
        }])
        settle_session.action_pos_session_closing_control()

        move = self.env['account.move'].with_context(default_move_type='out_invoice').create({'partner_id': self.partner.id})
        move.action_post()
        self.assertEqual(move.amount_total, 50)
        self.assertEqual(self.partner.total_due, 50, "Only the unsettled Customer Account part should be due, through the invoice")
        session_receivable_lines = session.move_id.line_ids.filtered(lambda l: l.account_id.account_type == 'asset_receivable')
        self.assertTrue(all(session_receivable_lines.mapped('reconciled')), "The closing entry's receivables should all be balanced")

        self.env['account.payment.register'].with_context(active_model='account.move', active_ids=move.ids).create({})._create_payments()
        self.assertEqual(self.partner.total_due, 0)
