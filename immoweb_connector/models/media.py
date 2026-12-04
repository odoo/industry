import hashlib
import io
import secrets

from PIL import Image, ImageOps, UnidentifiedImageError

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools import BinaryBytes


class ImmowebMedia(models.Model):
    _name = "immoweb.media"
    _description = "Immoweb Published Picture"

    binding_id = fields.Many2one("immoweb.binding", required=True, ondelete="cascade", index=True)
    company_id = fields.Many2one(related="binding_id.company_id", store=True, index=True)
    checksum = fields.Char(required=True, index=True)
    name = fields.Char(default="property.jpg", required=True)
    data = fields.Binary(attachment=True, required=True)
    access_token = fields.Char(required=True, default=lambda self: secrets.token_urlsafe(32), copy=False, groups="base.group_system")

    _content_unique = models.Constraint("UNIQUE(binding_id, checksum)", "An identical picture is only stored once per listing.")

    @api.model
    def _urls(self, binding, values):
        values = [value for value in values if value]
        if not values:
            return []
        base_url = self.env["ir.config_parameter"].sudo().get_str("web.base.url").rstrip("/")
        if not base_url.startswith("https://"):
            raise ValidationError("Set an HTTPS web.base.url so Immoweb can retrieve property photos.")
        urls = []
        for value in values:
            # Odoo 20 uses BinaryValue objects containing unencoded bytes.
            raw = value.content
            checksum = hashlib.sha256(raw).hexdigest()
            media = self.sudo().search([("binding_id", "=", binding.id), ("checksum", "=", checksum)], limit=1)
            if not media:
                try:
                    with Image.open(io.BytesIO(raw)) as image:
                        image = ImageOps.exif_transpose(image)
                        image = image.convert("RGBA")
                        canvas = Image.new("RGB", image.size, "white")
                        canvas.paste(image, mask=image.getchannel("A"))
                        output = io.BytesIO()
                        canvas.save(output, format="JPEG", quality=90)
                except (UnidentifiedImageError, OSError, ValueError) as exc:
                    raise ValidationError("A property picture cannot be converted to JPEG.") from exc
                media = self.sudo().create({
                    "binding_id": binding.id, "checksum": checksum,
                    "data": BinaryBytes(output.getvalue(), filename="property.jpg"),
                })
            urls.append(f"{base_url}/immoweb/picture/{media.id}/{media.access_token}/property.jpg")
        return urls
