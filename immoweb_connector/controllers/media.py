import hmac

from odoo import http
from odoo.http import request


class ImmowebMediaController(http.Controller):
    @http.route("/immoweb/picture/<int:media_id>/<string:token>/property.jpg", type="http", auth="public", methods=["GET"], csrf=False, save_session=False, sitemap=False)
    def picture(self, media_id, token, **kwargs):
        media = request.env["immoweb.media"].sudo().browse(media_id).exists()
        if not media or not hmac.compare_digest((media.access_token or "").encode(), token.encode()):
            return request.not_found()
        if not media.data:
            return request.not_found()
        stream = request.env["ir.binary"]._get_stream_from(media, "data", filename="property.jpg", mimetype="image/jpeg")
        response = stream.get_response(as_attachment=False, immutable=True)
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        return response
