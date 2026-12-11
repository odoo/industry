import logging

from .industry_case import IndustryCase

_logger = logging.getLogger(__name__)


class LoyaltyProgramsTest(IndustryCase):
    def test_loyalty_program_rules(self):
        imd = self.env['ir.model.data'].search([('module', 'in', self.installed_modules), ('model', 'in', ('loyalty.program', 'loyalty.rule'))])

        if not imd:
            return
        programs = self.env['loyalty.program'].browse(imd.filtered(lambda d: d.model == 'loyalty.program').mapped('res_id'))
        xml_rules = self.env['loyalty.rule'].browse(imd.filtered(lambda d: d.model == 'loyalty.rule').mapped('res_id'))

        for program in programs:
            program_xml_rules = xml_rules.filtered(lambda r: r.program_id == program)
            self.assertEqual(program_xml_rules, program.rule_ids, f"Program '{program.display_name}' has different rules than defined in XML")

    def test_loyalty_program_rewards(self):
        imd = self.env['ir.model.data'].search([('module', 'in', self.installed_modules), ('model', 'in', ('loyalty.program', 'loyalty.reward'))])

        if not imd:
            return
        programs = self.env['loyalty.program'].browse(imd.filtered(lambda d: d.model == 'loyalty.program').mapped('res_id'))
        xml_rewards = self.env['loyalty.reward'].browse(imd.filtered(lambda d: d.model == 'loyalty.reward').mapped('res_id'))

        for program in programs:
            program_xml_rewards = xml_rewards.filtered(lambda r: r.program_id == program)
            self.assertEqual(program_xml_rewards, program.reward_ids, f"Program '{program.display_name}' has different rewards than defined in XML")

    def test_loyalty_program_triggers(self):
        programs = self.env['ir.model.data'].search([('module', 'in', self.installed_modules), ('model', 'in', ('loyalty.program'))])
        if not programs:
            return
        for program in programs:
            self.assertTrue(self.env.ref(program.complete_name).trigger)

    # def test_discount_order_lines(self):
    #     order_lines = self.env['ir.model.data'].search([('module', 'in', self.installed_modules), ('model', 'in', ('sale.order.line'))])
    #     if not order_lines:
    #         return
    #     discount_order_lines = self.env['sale.order.line'].browse(order_lines.filtered(lambda d: d.model == 'sale.order.line').mapped('res_id')).filtered(lambda d: 'reward_id' in d._fields).filtered(lambda d: d.reward_id.reward_type == 'discount')
    #     if not discount_order_lines:
    #         return

    #     for ol in discount_order_lines:
    #         ol_price = ol.price_unit * ol.product_uom_qty * -1
    #         expected_price = ol_price * ol.reward_id.discount
    #         if ol.reward_id.discount_max_amount > 0.0 and expected_price > ol.reward_id.discount_max_amount:
    #             expected_price = ol.reward_id.discount_max_amount

    #         if ol.reward_id.discount_applicability == 'order':
    #             real_price = ol.order_id.amount_untaxed + ol_price
    #         else:
    #             discounted_products = ol.reward_id.discount_product_ids
    #             discounted_product_lines = ol.order_id.order_line.filtered(lambda d: d.product_id in discounted_products)
    #             real_price = sum(discounted_product_lines.mapped(lambda d: d.price_subtotal))

    #         self.assertEqual(expected_price, real_price, f"The total price of the discount order line {ol} is inaccurate")
