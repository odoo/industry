{
    'name': 'Service Logs',
    'category': 'Services',
    'depends': [
        'base_automation',
        'planning_field_service',
        'sale_crm',
        'sale_planning',
        'web_studio',
    ],
    'data': [
        'data/ir_module_module_dependency.xml',
        'data/ir_model.xml',
        'data/ir_model_fields.xml',
        'data/ir_access.xml',
        'data/ir_actions_server.xml',
        'data/base_automation.xml',
        'data/ir_ui_view.xml',
        'data/ir_actions_act_window.xml',
        'data/ir_ui_menu.xml',
    ],
    'license': 'OEEL-1',
    'author': 'Odoo S.A.',
    'cloc_exclude': [
        'data/ir_module_module_dependency.xml',
    ],
}
