import json

from odoo.exceptions import UserError

from odoo.addons.immoweb_connector.property_constants import PUBLICATION_DOMAIN


def migrate(cr, version):
    # Existing identities, credentials and requests stay in their original tables.
    # Reject legacy custom mappings rather than silently discard their behavior.
    cr.execute("SELECT 1 FROM immoweb_mapping LIMIT 1")
    if cr.fetchone():
        raise UserError("Port custom Immoweb mappings to product._immoweb_payload before upgrading.")
    cr.execute("""
        SELECT b.id, b.company_field, b.publish_domain, b.payload_defaults, m.model,
               EXISTS(SELECT 1 FROM immoweb_binding WHERE backend_id = b.id)
          FROM immoweb_backend b LEFT JOIN ir_model m ON m.id = b.model_id
    """)
    for backend_id, company_field, domain, defaults, model, linked in cr.fetchall():
        if company_field != "company_id" or json.loads(domain or "[]") not in ([], [list(term) for term in PUBLICATION_DOMAIN]) or json.loads(defaults or "{}"):
            raise UserError(f"Port custom filters/defaults on Immoweb connection {backend_id} to the product integration before upgrading.")
        if linked and model != "product.product":
            raise UserError("Migrate existing Immoweb listing links to products before upgrading.")
    # Removed ORM fields can leave their old SQL NOT NULL constraints behind.
    cr.execute("ALTER TABLE immoweb_backend ALTER COLUMN publish_domain DROP NOT NULL, ALTER COLUMN payload_defaults DROP NOT NULL")
