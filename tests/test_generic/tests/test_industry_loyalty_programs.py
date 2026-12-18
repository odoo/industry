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
        for program in programs.filtered(lambda p: self.env.ref(p.complete_name).program_type != 'gift_card'):
            self.assertTrue(self.env.ref(program.complete_name).trigger)
