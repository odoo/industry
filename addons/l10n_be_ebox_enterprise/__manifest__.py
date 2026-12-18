{
    'name': 'Integration e-Box Enterprise',
    'depends': [
        'certificate',
        'official_document_project',
        'project_todo',  # employees may create their own project tags
    ],
    'data': [
        'security/ir.access.csv',
        'data/documents_document_data.xml',
        'views/ebox_enterprise_message_views.xml',
        'views/project_task_views.xml',
        'views/res_partner_views.xml',
        'views/res_config_settings_views.xml',
    ],
    'license': 'OEEL-1',  # TODO: Define which license we use for integration modules
    'author': 'Odoo S.A.',
}
