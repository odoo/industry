# Part of Odoo. See LICENSE file for full copyright and licensing details.

import ast
import os
import pathlib

from odoo.tests.common import TransactionCase


def get_industry_path():
    return os.path.abspath(__file__).split('tests/test_generic/')[0]


def get_data_files(module_path):
    """ Return the files the module loads as data, relative to the module, wherever
    they are in it. Any other file of the module is not guaranteed to be loaded. """
    manifest = ast.literal_eval(pathlib.Path(module_path, '__manifest__.py').read_text(encoding='utf-8'))
    return set(manifest.get('data', []))


def get_modules():
    industry_path = get_industry_path()
    industries = [
        m for m in os.listdir(industry_path)
        if os.path.isdir(industry_path + m)
        and os.path.isdir(industry_path + m + '/data')
    ]
    return industries


class IndustryCase(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        modules = cls.env['ir.module.module'].search(
            [('name', 'in', get_modules()), ('state', '=', 'installed')]
        )
        cls.installed_modules = modules.mapped('name')
        cls.installed_industries = modules.filtered('application').mapped('name')
