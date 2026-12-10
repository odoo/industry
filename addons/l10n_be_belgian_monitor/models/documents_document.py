# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class DocumentsDocument(models.Model):
    _inherit = 'documents.document'

    l10n_be_bm_reference = fields.Char(
        string="Belgian Monitor Reference",
        index='btree_not_null',
        readonly=True,
        copy=False,
    )
