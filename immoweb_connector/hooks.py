def post_init_hook(env):
    env["ir.model.data"].search([
        ("module", "=", "immoweb_connector"), ("model", "=", "immoweb.property.type"),
    ]).write({"noupdate": True})


def uninstall_hook(env):
    # Generated server actions must not survive removal of the Python connector.
    env["immoweb.backend"].sudo().search([]).automation_ids.unlink()
