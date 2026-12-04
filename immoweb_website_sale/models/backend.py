from odoo import models


class ImmowebBackend(models.Model):
    _inherit = "immoweb.backend"

    def _related_paths(self):
        return {
            **super()._related_paths(),
            "product_tmpl_id.product_template_image_ids": "product.image",
        }
