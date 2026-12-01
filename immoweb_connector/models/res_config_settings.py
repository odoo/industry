from odoo import api, fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    immoweb_enabled = fields.Boolean(string="Publish automatically to Immoweb")
    immoweb_boost_enabled = fields.Boolean(string="Allow Rocket Boost purchases")
    immoweb_environment = fields.Selection([("test", "Immoweb TEST"), ("production", "Immoweb production")], default="test")
    immoweb_api_key = fields.Char(string="Immoweb API key", groups="base.group_system")
    immoweb_auth_username = fields.Char(string="Immoweb PRO email", groups="base.group_system")
    immoweb_auth_password = fields.Char(string="Immoweb PRO password", groups="base.group_system")
    immoweb_refresh_token = fields.Char(string="Refresh token", groups="base.group_system")
    immoweb_access_token = fields.Char(string="Access token", groups="base.group_system")
    immoweb_offerer_id = fields.Char(string="Agency reference")
    immoweb_source_system = fields.Char(string="Software name", default="Odoo")
    immoweb_last_error = fields.Text(string="Connection status", readonly=True)

    @api.model
    def _immoweb_backend(self, company=None, create=False):
        company = company or self.env.company
        backend = self.env["immoweb.backend"].search([("company_id", "=", company.id)], limit=1)
        if not backend and create:
            backend = self.env["immoweb.backend"].create({"name": f"{company.name} / Immoweb", "company_id": company.id})
        return backend

    @api.model
    def get_values(self):
        values = super().get_values()
        backend = self._immoweb_backend()
        if backend:
            for key in self._immoweb_settings_fields():
                value = backend[key]
                values["immoweb_" + key] = False if key in ("access_token", "refresh_token") else value
        return values

    @api.model
    def _immoweb_settings_fields(self):
        return [
            "enabled", "boost_enabled", "environment", "api_key", "auth_username", "auth_password",
            "refresh_token", "access_token", "offerer_id", "source_system", "last_error",
        ]

    def set_values(self):
        super().set_values()
        self.ensure_one()
        backend = self._immoweb_backend(self.company_id, create=True)
        backend._assert_admin()
        values = {
            key: self["immoweb_" + key]
            for key in self._immoweb_settings_fields() if key != "last_error"
        }
        # Never overwrite a refresh token rotated after this Settings form opened.
        # Tokens are only entered here; current stored tokens are not sent to the UI.
        for key in ("access_token", "refresh_token"):
            if not values[key]:
                values.pop(key)
        backend.write(values)
        backend.action_apply()

    def action_immoweb_status(self):
        self.ensure_one()
        self.execute()
        return self._immoweb_backend(self.company_id, create=True).action_open_bindings()

    def action_immoweb_products(self):
        self.ensure_one()
        self.execute()
        return self.env["ir.actions.actions"]._for_xml_id("immoweb_connector.action_property_products")

    def action_immoweb_boosts(self):
        self.ensure_one()
        self.execute()
        return self._immoweb_backend(self.company_id, create=True).action_open_boosts()

    def action_immoweb_boost_consumption(self):
        self.ensure_one()
        self.execute()
        return self._immoweb_backend(self.company_id, create=True).action_boost_consumption()

    def action_immoweb_boost_periods(self):
        self.ensure_one()
        self.execute()
        return self._immoweb_backend(self.company_id, create=True).action_open_boosts(periods=True)
