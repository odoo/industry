import ast
import logging
import optparse
import os
import pathlib
import re
import shutil
import subprocess
import sys
import threading

from odoo.cli.command import Command
from odoo.modules import db
from odoo.modules.registry import Registry
from odoo.service import server
from odoo.tools import config

from odoo import api
from odoo.addons.base_automation.models import base_automation

sys.path.append(pathlib.Path(__file__).parent.parent.parent.parent.as_posix())
import utils

_logger = logging.getLogger(__name__)

ROOT_PATH = pathlib.Path(__file__).parent.parent.parent.parent


def job_log_level(status, duration):
    return (logging.ERROR if status != 'done'
        else logging.WARNING if duration > 10
        else logging.INFO if duration > 1
        else logging.DEBUG)


base_automation.job_log_level = job_log_level


def get_industry_db_name(industry_module):
    with open(utils.IndustryUtils().get_manifest(industry_module), encoding="utf-8") as f:
        display_name = ast.literal_eval(f.read()).get('name') or industry_module
    db_name = re.sub(r'[^a-zA-Z0-9]+', '_', display_name).strip('_') or industry_module
    return db_name[:32]


def duplicate(db_original_name, db_name):
    _logger.info("Duplicate database `%s` to `%s`.", db_original_name, db_name)
    subprocess.run(["createdb", db_name, "-T", db_original_name], check=True)

    from_fs = config.filestore(db_original_name)
    to_fs = config.filestore(db_name)
    if os.path.exists(from_fs) and not os.path.exists(to_fs):
        shutil.copytree(from_fs, to_fs, dirs_exist_ok=True)


class Test_Industry(Command):
    def run(self, args):
        parser = config.parser
        group = optparse.OptionGroup(parser, "Industry Configuration")
        group.add_option('--all', dest='all', action='store_true', help='Install all industry modules found in the industry folder')
        group.add_option('--industries', dest='industries', help='List of industry modules to install')
        group.add_option('--singledb', dest='singledb', help='Duplicate the database and loads each industry module in its own database')
        group.add_option('--drop-if-exists', dest='drop_if_exists', action='store_true', help='Dropdb if it already exists')
        group.add_option('--industry-demo', dest='industry_demo', action='store_true', help='Load industry modules with demo data')

        parser.add_option_group(group)
        config.parse_config(['--no-http'] + args, setup_logging=True)

        # To Remove
        _logger.info("Modified modules from config: %s" % set(config['industries'].split(',')))
        all_industries = sorted(
            p.name for p in ROOT_PATH.iterdir()
            if p.is_dir() and (p / '__manifest__.py').exists()
        )

        if config.get('all'):
            industry_modules = all_industries
        else:
            modified_modules = (config['industries'] or '').split(',')
            if not modified_modules:
                industry_modules = all_industries
            elif all(mod.startswith('test_') for mod in modified_modules):
                tested_mod = {mod.removeprefix('test_') for mod in modified_modules}
                industry_modules = sorted(tested_mod & set(all_industries)) or all_industries
            else:
                industry_modules = sorted({mod for mod in modified_modules if not mod.startswith('test_')})

        # To Remove
        _logger.info("Modified modules after filtering: %s" % industry_modules)

        if not industry_modules:
            raise ValueError("You must provide industry modules to install using --industries=industry_module or use --all")
        config['init'] = []
        test_enable = config['test_enable']
        config['test_enable'] = False
        test_tags = config['test_tags']
        if test_tags == "+standard" and test_enable:
            test_tags = None
        config['test_tags'] = ''
        os.environ['ODOO_REGISTRY_LRU_SIZE'] = str(1)  # don't keep all registry in memory, and ensure a single registry when running tests

        init_db = config["db_name"][0]
        registry = None

        if test_enable:
            from odoo.tests.result import OdooTestResult  # noqa: PLC0415

        for industry_module in industry_modules:
            try:
                install = True
                target_db = str(init_db)
                if not config.get('singledb'):
                    target_db += '-' + get_industry_db_name(industry_module)
                    if db.exist(target_db):
                        if config.get('drop_if_exists'):
                            db.drop(target_db)
                        elif test_enable:
                            _logger.info('Database %s already exists, skipping industry module install%s', target_db, industry_module)
                            install = False
                        else:
                            raise ValueError(f"Database {target_db} already exists, use --drop-if-exists to drop it before installing the industry module {industry_module}")
                    if install:
                        duplicate(init_db, target_db)
                threading.current_thread().dbname = target_db
                registry = Registry(target_db)
                if install:
                    with registry.cursor() as cr:
                        env = api.Environment(cr, api.SUPERUSER_ID, {})
                        with_demo = config.get('industry_demo') or config['with_demo']
                        _logger.info('Loading module %s into database %s %s', industry_module, target_db, with_demo and 'with demo data' or '')
                        zip_content = utils.IndustryUtils().get_zip(industry_module)
                        env['ir.module.module'].with_context(data_module=True)._import_zipfile(zip_content, force=False, with_demo=with_demo)
                        env.cr.commit()
                if test_enable:
                    try:
                        config['test_enable'] = True
                        registry._assertion_report = OdooTestResult()
                        test_modules = ['test_generic']
                        test_industry_name = f'test_{industry_module}'
                        if (ROOT_PATH / "tests" / test_industry_name).exists():
                            test_modules.append(test_industry_name)
                        with registry.cursor() as cr:
                            env = api.Environment(cr, api.SUPERUSER_ID, {})
                            modules = env['ir.module.module'].search([('name', 'in', test_modules), ('state', '!=', 'installed')])
                            if modules:
                                modules.button_immediate_install()
                        if test_tags:
                            config['test_tags'] = test_tags
                        else:
                            config['test_tags'] = ','.join([f"/{module}" for module in test_modules])

                        config['db_name'] = target_db
                        threading.current_thread()._testing_industry_module = industry_module
                        _logger.info('Running tests for industry module %s in database %s', industry_module, target_db)
                        server.start(preload=[target_db], stop=True)
                    finally:
                        config['test_enable'] = False
                        config['test_tags'] = ''
                        config['init'] = []
            except Exception:
                _logger.exception('Error while installing industry module %s', industry_module)
