# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    l10n_be_ebox_enterprise_mode = fields.Selection(
        selection=[
            ('sim', "Simulation"),
            ('prod', "Production"),
        ],
        string="e-Box Environment",
        default='sim',
        required=True,
    )
    l10n_be_ebox_enterprise_client_id = fields.Char(
        string="e-Box OAuth Client ID",
        groups='base.group_system',
    )
    l10n_be_ebox_enterprise_certificate_id = fields.Many2one(
        comodel_name='certificate.certificate',
        string="e-Box Certificate",
        domain="[('company_id', '=', id), ('private_key_id', '!=', False)]",
        groups='base.group_system',
    )
