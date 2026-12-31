{
    'name': 'Property Developer',
<<<<<<< 61ffec34cf13f9d8745a9a747915414e36c6958d
    'version': '2.16',
||||||| 77232bce08938ff108446c9093907f7346b8a2bb
    'version': '1.23',
=======
    'version': '1.24',
>>>>>>> 85e850a04e9e8e1e23a536278c52c48d710a4467
    'category': 'Construction',
    'depends': [
        'base_industry_data',
        'construction',
        'mrp_account',
        'web_gantt',
        'web_studio',
    ],
    'data': [
        'data/ir_module_module_dependency.xml',
        'data/product_pricelist.xml',
        'data/res_config_settings.xml',
        'data/stock_location.xml',

        'features/product/automate_cost_update.xml',
        'features/product/pricelist_margin.xml',

        'features/remarks/project_project.xml',
        'features/remarks/project_task.xml',
        'features/remarks/menus_and_task_override.xml',
        'data/project_tags.xml',

        'features/sale/sol_numbering.xml',
        'features/stock/so_worksite_loc/so_worksite_loc.xml',
        'features/stock/route_configs.xml',
        'features/stock/so_confirm_link_stock.xml',
        'features/mrp/so_confirm_link_mrp.xml',
        'features/bom_template/bom_template_and_routes.xml',
        'features/bom_cost/bom_cost.xml',
        'features/bom_template/sol_bom_access.xml',
        'features/bom_cost/so_bom_cost_updates.xml',
        'features/stock/so_worksite_loc/bridge_so_bom_cost_updates.xml',
        'features/stock/so_stock.xml',
        'features/purchase/po_confirm_link_picking.xml',
        'features/project/so_o2m.xml',
        'features/mrp/delivery_progress.xml',
        'features/sale/contract_type.xml',
        'features/sale/discount_split_on_lines.xml',
        'features/mrp/work_breakdown_structure/override_deadline_with_custom_field.xml',
        'features/mrp/work_breakdown_structure/work_breakdown_structure.xml',


        'features/product/cost_nature.xml',
        'data/product_category.xml',

        'features/spreadsheet_dashboard/progress_approver.xml',
        'features/spreadsheet_dashboard/reports.xml',

        'data/views_standard.xml',
        'data/qweb_view.xml',


        'data/products.xml',
        'data/products_with_boms.xml',
        'data/sale_order_template.xml',
        'data/sale_order_template_line.xml',
    ],
    'demo': [
        'demo/product_pricelist.xml',
        'demo/stock_location.xml',
        'demo/res_company.xml',
        'demo/project_project.xml',
        'demo/carport_showcase.xml',
        'demo/remarks.xml',
        'demo/ir_attachment.xml',
    ],
    'cloc_exclude': [
        'data/ir_module_module_dependency.xml',
        'data/qweb_view.xml',
    ],
    'images': ['images/main.png'],
    'license': 'OEEL-1',
    'application': True,
    'author': 'Odoo S.A.',
    'url': "https://www.odoo.com/trial?industry&selected_app=construction_developer",
    'website': "https://www.odoo.com/all-industries",
}
