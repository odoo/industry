{
    'name': 'Test Nonprofit Organization',
    'category': 'Hidden/Tests',
    'description': "Tests for the Nonprofit Organization industry module.",
    'depends': ['base', 'website_sale', 'payment_demo'],
    'assets': {
        'web.assets_tests': [
            'test_non_profit_organization/static/tests/tours/*.js',
        ],
    },
    'license': 'LGPL-3',
    'author': 'Odoo S.A.',
}
