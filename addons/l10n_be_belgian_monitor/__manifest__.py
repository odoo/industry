# Part of Odoo. See LICENSE file for full copyright and licensing details.
{
    'name': "Belgium - Belgian Monitor",
    'version': '1.0',
    'countries': ['be'],
    'category': 'Accounting/Localizations',
    'summary': "Follow the publications of your clients in the Belgian Monitor",
    'description': """
Belgian Monitor (Moniteur belge / Belgisch Staatsblad)
======================================================
Synchronizes the publications of the Belgian Monitor with Odoo.
Fetches the publications of the legal persons annexes of the Belgian Monitor
for the contacts having a Belgian enterprise number.
    """,
    'author': 'Odoo S.A.',
    'depends': [
        'databases',
        'documents',
        'documents_project',
        'equity',
        'project',
    ],
    'auto_install': True,
    'data': [
        'data/ir_cron_data.xml',
        'views/res_partner_views.xml',
    ],
    'license': 'OEEL-1',
}
