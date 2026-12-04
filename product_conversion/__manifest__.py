{
    'name': 'Product Conversion & Grading Management',
    'version': '1.5',
    'category': 'Supply Chain',
    'depends': [
        'mrp',
        'web_studio',
    ],
    'data': [
        'data/ir_module_module_dependency.xml',
        'data/res_config_settings.xml',
        'data/ir_model.xml',
        'data/ir_access.xml',
        'data/ir_model_fields.xml',
        'data/stock_picking_type.xml',
        'data/ir_actions_server.xml',
        'data/ir_ui_view.xml',
        'data/base_automation.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'product_conversion/static/src/js/patch.js',
            'product_conversion/static/src/xml/main.xml',
        ],
    },
    "cloc_exclude": [
        'data/ir_module_module_dependency.xml',
        "static/src/xml/main.xml",
    ],
    'license': 'OEEL-1',
    'images': ['images/main.png'],
    'author': 'Odoo S.A.',
}
