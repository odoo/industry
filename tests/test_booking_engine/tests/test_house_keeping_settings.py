from datetime import timedelta

from odoo.tests.common import TransactionCase, new_test_user
from odoo.tests import Form
from odoo.fields import Datetime
from odoo import Command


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
            'automation_on_task_stage_modified',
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

    def _setting_house_keeping(self, enabled):
        with Form(self.env['res.config.settings']) as settings_form:
            settings_form.x_module_house_keeping = enabled
        settings = settings_form.save()
        settings.execute()

    def _assert_hk_enabled(self):
        # CHECKING ACTIVED AUTOMATION AND CRON
        for rt in self.action_server_to_test:
            self.assertTrue(self.env.ref(f'booking_engine.{rt}').active)
        # CONFIRMING FIELDS AND ACTION REMOVED FROM CLOC
        for ce in self.cloc_entries:
            target_record = self.env.ref(f'booking_engine.{ce}')
            entry_model = 'ir.actions.server' if ce.startswith('server_action') else 'ir.model.fields'
            cloc_data = self.env['ir.model.data'].search([
                ('name', '=', f'booking_engine_{ce}'),
                ('model', '=', entry_model),
                ('module', '=', '__cloc_exclude__'),
                ('res_id', '=', target_record.id),
            ])
            self.assertFalse(
                cloc_data,
                f"CLOC exclusion for {ce} still exists: model={cloc_data.model}, res_id={cloc_data.res_id}"
            )
        # CHECKING GROUP "INHERITANCE"
        self.assertIn(self.hk_group, self.regular_group.implied_ids)
        # CHECKING GROUP RIGHT
        # as for now group_house_keeping doesn't give "real" rights
        # it's more used as flagged to show/hide the house keeping menus
        # so i'm just testing the loaded menus
        self.regular_user.invalidate_recordset()
        self.env.transaction.clear()
        loaded_menus = self.env['ir.ui.menu'].with_user(self.regular_user).load_menus(debug=False)
        for menu in self.hk_menus:
            self.assertIn(menu.id, loaded_menus)

    def _assert_hk_disabled(self):
        # CHECKING ACTIVED AUTOMATION AND CRON
        for rt in self.action_server_to_test:
            self.assertFalse(self.env.ref(f'booking_engine.{rt}').active)
        # CONFIRMING FIELDS AND ACTION REMOVED FROM CLOC
        for ce in self.cloc_entries:
            target_record = self.env.ref(f'booking_engine.{ce}')
            entry_model = 'ir.actions.server' if ce.startswith('server_action') else 'ir.model.fields'
            cloc_data = self.env['ir.model.data'].search([
                ('name', '=', f'booking_engine_{ce}'),
                ('model', '=', entry_model),
                ('module', '=', '__cloc_exclude__'),
                ('res_id', '=', target_record.id),
            ])
            self.assertTrue(
                cloc_data,
                f"CLOC exclusion for {ce} should exists: model={cloc_data.model}, res_id={cloc_data.res_id}"
            )
            self.assertTrue(len(cloc_data) == 1)
        # CHECKING GROUP "INHERITANCE"
        self.assertFalse(self.hk_group in self.regular_group.implied_ids)
        # CHECKING GROUP RIGHT
        self.regular_user.invalidate_recordset()
        self.env.transaction.clear()
        loaded_menus = self.env['ir.ui.menu'].with_user(self.regular_user).load_menus(debug=False)
        for menu in self.hk_menus:
            self.assertNotIn(menu.id, loaded_menus)

    def test_on_action_activate_house_keeping(self):
        """Testing the activation of house keeping"""
        self._setting_house_keeping(True)
        self._assert_hk_enabled()

    def test_on_on_action_activate_house_keeping(self):
        """Testing ON - ON house_keeping activation"""
        self._setting_house_keeping(True)
        self._setting_house_keeping(True)
        self._assert_hk_enabled()

    def test_on_off_action_activate_house_keeping(self):
        """Testing ON - OFF house_keeping activation """
        self._setting_house_keeping(True)
        self._setting_house_keeping(False)
        self._assert_hk_disabled()

    def test_on_off_on_action_activate_house_keeping(self):
        """Testing the ON-OFF-ON of house keeping"""
        self._setting_house_keeping(True)
        self._setting_house_keeping(False)
        self._setting_house_keeping(True)
        self._assert_hk_enabled()

    def test_on_off_off_action_activate_house_keeping(self):
        """Testing ON - OFF - OFF house_keeping activation """
        self._setting_house_keeping(True)
        self._setting_house_keeping(False)
        self._setting_house_keeping(False)
        self._assert_hk_disabled()

    def test_when_off_check_in_and_clean_do_nothing(self):
        """ When House Keeping is off, checking a guest in
        or moving a task to clean should change nothing"""
        # Making sure House keeping is OFF
        self._setting_house_keeping(True)
        self._setting_house_keeping(False)
        # Set up
        today = Datetime.today()
        partner = self.env['res.partner'].create({'name': 'Test Guest'})
        role = self.env['planning.role'].create({
            'name': 'HK Off role',
            'sync_shift_rental': True,
            'x_resource_category': 'stay_offer',
        })
        room_offer = self.env['product.product'].create({
            'name': 'HK off room offer',
            'type': 'service',
            'rent_periodicity': 'nights',
            'pickup_time': 18.0,
            'return_time': 9.0,
            'planning_enabled': True,
            'planning_role_id': role.id,
            'x_is_a_room_offer': True
        })
        resource = self.env['resource.resource'].create({
            'name': 'Room 101',
            'resource_type': 'material',
            'role_ids': [Command.link(role.id)],
            'x_occupancy': 'vacant'
        })
        # Generate check in (command confirmed + slot + livraison/pickup)
        order = self.env['sale.order'].with_context(in_rental_app=True).create({
            'partner_id': partner.id,
            'rental_start_date': today,
            'rental_return_date': today + timedelta(days=1),
            'order_line': [
                Command.create({
                    'product_id': room_offer.id,
                    'product_uom_qty': 1
                })
            ]
        })
        order.action_confirm()
        slot = order.order_line.planning_slot_ids[:1] or self.env['planning_slot'].create({
            'role_id': role.id,
            'resource_ids': resource.ids,
            'sales_line_id': order.order_line.id,
            'start_datetime': today,
            'end_datetime': today + timedelta(days=1)
        })
        if not slot.resource_ids:
            slot.resource_ids = resource.ids

        order.order_line.qty_delivered = 1

        self.assertEqual(
            resource.x_occupancy,
            'vacant',
            "Ressource occupancy should remain 'vacant' on check-in when House Keeping is off"
        )

        hk_project = self.env['project.project'].search(
            [('x_is_house_keeping_project', '=', True)], limit=1
            ) or self.env['project.project'].create({
                'name': 'Housekeeping Project',
                'x_is_house_keeping_project': True
            })
        stage_to_clean = self.env.ref('booking_engine.project_task_type_15')
        stage_clean = self.env.ref('booking_engine.project_task_type_17')

        task = self.env['project.task'].create({
            'name': 'Room 101 cleaning',
            'project_id': hk_project.id,
            'x_resource_id': resource.id,
            'stage_id': stage_to_clean.id
        })
        initial_occupancy = resource.x_occupancy
        initial_ongoing_task = resource.x_ongoing_task_id

        task.write({'stage_id': stage_clean.id})

        self.assertEqual(
            resource.x_occupancy,
            initial_occupancy,
            "Resource occupancy should not change when moving a task to clean while House Keeping is off"
        )
        self.assertEqual(
            resource.x_ongoing_task_id,
            initial_ongoing_task,
            "Ongoing task on resource should not be cleared by House Keepingautomation when House Keeping is off"
        )
