from datetime import timedelta

from odoo.tests.common import TransactionCase, new_test_user
from odoo import fields


class BookingEngineHouseKeepingSettingsTestCase(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.regular_group = cls.env.ref('base.group_user_regular')
        cls.hk_group = cls.env.ref('booking_engine.group_house_keeping')
        cls.regular_user = new_test_user(
            cls.env,
            login='hk_regular_user',
            groups='base.group_user,base.group_user_regular',
        )
        cls.action_server_to_test = [
            'automation_on_check_in',
            'automation_on_check_out',
            'automation_on_task_stage_clean',
            'automation_on_task_stage_ready',
            'ir_cron_house_keeping_daily_update',
        ]
        cls.cloc_entries = [
            'x_ongoing_task_id_field_resource_resource',
            'x_is_in_stage_clean_field_resource_resource',
            'x_cleaning_color_field_project_task',
            'x_occupancy_color_field_resource_resource',
            'server_action_set_resources_occupied',
            'server_action_set_resources_vacant',
            'server_action_set_task_ready_if_no_approvers',
            'server_action_check_has_right_to_approve_tasks',
            'server_action_update_rooms',
            'server_action_assign_house_keeping_tasks',
        ]
        cls.hk_menus = (
            cls.env.ref('booking_engine.menu_house_keeping')
            | cls.env.ref('booking_engine.booking_engine_house_keeping_menu')
        )

    def _ready_cron_ids(self):
        self.env.flush_all()
        jobs = self.env['ir.cron']._get_all_ready_jobs(self.env.cr)
        return [job['id'] for job in jobs]

    def _set_house_keeping(self, enabled):
        self.env['res.config.settings'].create({
            'x_setting_house_keeping': enabled,
        }).execute()

    def _assert_hk_enabled(self, enabled):
        # Checking automation and cron activation
        for rt in self.action_server_to_test:
            if enabled:
                # If house keeping (HK) activated
                self.assertTrue(self.env.ref(f'booking_engine.{rt}').active, f"{rt} shoud be active")
            else:
                self.assertFalse(self.env.ref(f'booking_engine.{rt}').active, f"{rt} shoudn't be active")
        # CLOC
        for ce in self.cloc_entries:
            target_record = self.env.ref(f'booking_engine.{ce}')
            entry_model = 'ir.actions.server' if ce.startswith('server_action') else 'ir.model.fields'
            cloc_data = self.env['ir.model.data'].search([
                ('name', '=', f'booking_engine_{ce}'),
                ('model', '=', entry_model),
                ('module', '=', '__cloc_exclude__'),
                ('res_id', '=', target_record.id),
            ])
            if enabled:
                # Confirming fields and action removed from CLOC if Hk activate
                self.assertFalse(cloc_data, f"CLOC exclusion for {ce} still exists (ids={cloc_data.ids})")
            else:
                # Confirming fields and action are correctly added to CLOC when HK deactivated
                self.assertEqual(len(cloc_data), 1,
                    f"Expected exactly 1 CLOC exclusion for {ce}, found {len(cloc_data)}")
        # Checking group "inheritance"
        if enabled:
            self.assertIn(self.hk_group, self.regular_group.implied_ids)
        else:
            self.assertNotIn(self.hk_group, self.regular_group.implied_ids)
        # Checking group right by confirming the right menus are loaded depending on setting state
        self.env.invalidate_all()
        loaded_menus = self.env['ir.ui.menu'].with_user(self.regular_user).load_menus(debug=False)
        if enabled:
            for menu in self.hk_menus:
                self.assertIn(menu.id, loaded_menus)
        else:
            for menu in self.hk_menus:
                self.assertNotIn(menu.id, loaded_menus)
        # Checking if cron job job is correctly picked up by scheduler
        cron = self.env.ref('booking_engine.ir_cron_house_keeping_daily_update')
        cron.nextcall = fields.Datetime.now() - timedelta(hours=1)
        if enabled:
            self.assertIn(cron.id, self._ready_cron_ids(),
            "'booking_engine.ir_cron_house_keeping_daily_update' should be picked-up by the scheduler")
        else:
            self.assertNotIn(cron.id, self._ready_cron_ids(),
            "'booking_engine.ir_cron_house_keeping_daily_update' shouldn't be picked-up by the scheduler")

    def test_off_on_action_activate_house_keeping(self):
        """Fresh install starts with house keeping off, then activating it works"""
        # A fresh install must start with the full "off" state (automations, cron, CLOC, group)
        self._assert_hk_enabled(False)
        self._set_house_keeping(True)
        self._assert_hk_enabled(True)

    def test_on_off_action_activate_house_keeping(self):
        """Testing the activation then deactivation of house keeping"""
        self._set_house_keeping(True)
        self._assert_hk_enabled(True)
        self._set_house_keeping(False)
        self._assert_hk_enabled(False)
