# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import timedelta

from odoo import Command
from odoo.tests.common import TransactionCase, new_test_user


class ActionServerTestCase(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['res.config.settings'].create({'group_field_service_allow_geolocation': True}).execute()
        cls.partner = cls.env['res.partner'].create({'name': 'Customer'})
        cls.lead = cls.env['crm.lead'].create({'name': 'Solar Panels', 'type': 'opportunity', 'partner_id': cls.partner.id})
        cls.product = cls.env['product.product'].create({'name': 'Installation', 'type': 'service'})
        cls.order = cls._create_order(cls.lead)
        cls.shift = cls._create_shift(cls.order.order_line)

    @classmethod
    def _create_order(cls, lead):
        return cls.env['sale.order'].create({
            'partner_id': cls.partner.id,
            'opportunity_id': lead.id,
            'order_line': [Command.create({'product_id': cls.product.id})],
        })

    @classmethod
    def _create_shift(cls, sale_line):
        return cls.env['planning.slot'].create({'sale_line_id': sale_line.id})

    def _get_logs(self, shifts):
        return self.env['x_service_log'].search([('x_slot_id', 'in', shifts.ids)])

    def test_open_and_close_log(self):
        self.shift.with_context(geolocation={'success': True, 'latitude': 50.4669, 'longitude': 4.8675}).write({'state': '3_in_progress'})
        log = self._get_logs(self.shift)
        self.assertEqual(len(log), 1, "Starting a shift linked to an opportunity should open a log.")
        self.assertEqual(log.x_lead_id, self.lead, "The log should be linked to the opportunity of the sale order.")
        self.assertEqual(log.x_stage_id, self.lead.stage_id, "The log should keep the opportunity stage at the start.")
        self.assertEqual(log.x_start_location_url, 'https://maps.google.com?q=50.4669,4.8675', "The start position should be stored as a map link.")
        self.assertFalse(log.x_end_datetime, "The log should stay open while the shift is in progress.")
        self.assertEqual(self.lead.x_service_log_ids, log, "The log should be listed on the opportunity.")

        self.shift.with_context(geolocation={'success': False, 'message': 'User denied Geolocation'}).write({'state': '2_published'})
        self.assertTrue(log.x_end_datetime, "Moving the shift back from in progress should close its log.")
        self.assertFalse(log.x_end_location_url, "A denied position should not be stored.")
        self.assertEqual(log.x_duration, 0.25, "A visit shorter than 15 minutes should count as 15 minutes, like the field service timesheet.")
        log.x_end_datetime = log.x_start_datetime + timedelta(minutes=20)
        self.assertEqual(log.x_duration, 0.5, "The visit duration should be rounded up to the next 15 minutes.")
        end_datetime = log.x_end_datetime

        self.shift.write({'state': '3_in_progress'})
        self.shift.write({'state': '4_completed'})
        logs = self._get_logs(self.shift)
        self.assertEqual(len(logs), 2, "Restarting the shift should open a new log.")
        self.assertTrue(all(logs.mapped('x_end_datetime')), "Completing the shift should close the new log.")
        self.assertEqual(log.x_end_datetime, end_datetime, "Completing the shift should not change the previous log.")

    def test_log_only_shifts_with_opportunity(self):
        shift_without_lead = self._create_shift(self._create_order(self.env['crm.lead']).order_line)
        shift_without_order = self._create_shift(self.env['sale.order.line'])
        shift_with_lead_only = self._create_shift(self.env['sale.order.line'])
        shift_with_lead_only.x_opportunity_id = self.lead
        shifts = self.shift | shift_without_lead | shift_without_order | shift_with_lead_only
        shifts.write({'state': '3_in_progress'})
        self.assertEqual(self._get_logs(shifts).x_slot_id, self.shift | shift_with_lead_only, "Only the shifts linked to an opportunity should be logged.")
        self.assertEqual(self._get_logs(shift_with_lead_only).x_lead_id, self.lead, "An opportunity selected on the shift should be logged without a sale order.")

    def test_technician_shift(self):
        technician = new_test_user(self.env, login='technician', groups='planning.group_planning_user')
        manager = new_test_user(self.env, login='manager', groups='planning.group_planning_manager')
        employee = self.env['hr.employee'].create({'name': 'Technician', 'user_id': technician.id})
        self.shift.write({'resource_ids': employee.resource_id.ids, 'state': '2_published'})
        self.shift.with_user(technician).action_sign_in()
        log = self._get_logs(self.shift)
        self.assertEqual(log.x_user_id, technician, "The log should be opened by the technician signing in.")
        self.shift.with_user(technician).action_complete()
        self.assertTrue(log.x_end_datetime, "Completing the shift should close the technician's log.")

        self.shift.with_user(manager).action_sign_in()
        self.assertEqual((self._get_logs(self.shift) - log).x_user_id, technician, "The log should be on the technician of the shift, not on the manager starting it.")

    def test_merge_opportunities_keeps_logs(self):
        lead = self.env['crm.lead'].create({'name': 'Solar Panels (duplicate)', 'type': 'opportunity', 'partner_id': self.partner.id})
        shifts = self.shift | self._create_shift(self._create_order(lead).order_line)
        shifts.write({'state': '3_in_progress'})
        logs = self._get_logs(shifts)
        merged_lead = (self.lead | lead).merge_opportunity()
        self.assertEqual(len(logs.exists()), 2, "Merging opportunities should keep their logs.")
        self.assertEqual(logs.x_lead_id, merged_lead, "The logs should follow their shifts to the merged opportunity.")
        self.assertEqual(merged_lead.x_service_log_ids, logs, "The logs should be listed on the merged opportunity.")
