# Part of Odoo. See LICENSE file for full copyright and licensing details.
import ast
import os
import pathlib
from datetime import UTC, datetime
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile


class IndustryUtils:
    def __init__(self):
        self.industry_path = pathlib.Path(__file__).parent
        self.odoo_path = os.path.join(self.industry_path / '../odoo/addons/')
        self.enterprise_path = os.path.join(self.industry_path / '../enterprise/')
        self.python_addons_path = os.path.join(self.industry_path / 'addons/')

    def get_zip(self, module_names: str):
        output = BytesIO()
        zf = ZipFile(output, "w", ZIP_DEFLATED)
        industry_modules = self.get_industry_dependencies(module_names)
        dirs = [self.industry_path / module for module in industry_modules]
        for dir in dirs:
            for dirname, _, files in os.walk(dir):
                zip_dirname = os.sep.join(dirname.split(os.sep)[len(self.industry_path.parts):])
                zf.write(dirname, zip_dirname)
                for filename in files:
                    zf.write(os.path.join(dirname, filename), os.path.join(zip_dirname, filename))
        zf.close()
        return output

    def get_manifest(self, industry: str):
        return str(self.industry_path) + '/' + industry + '/__manifest__.py'

    def is_industry(self, module: str):
        return os.path.exists(self.get_manifest(module))

    def get_all_industries(self):
        return [name for name in os.listdir(self.industry_path) if self.is_industry(name)]

    def get_dependencies(self, module_names: str, full_standard_list: bool = False):
        modules = [m.strip() for m in module_names.split(',')]
        industries = {module for module in modules if self.is_industry(module)}
        other_dep = set()
        to_check = list(modules)
        while to_check:
            current_module = to_check.pop()
            manifest_file = self.get_manifest(current_module)
            if full_standard_list:
                if not os.path.exists(manifest_file):
                    manifest_file = os.path.join(self.python_addons_path, current_module, '__manifest__.py')
                if not os.path.exists(manifest_file):
                    manifest_file = os.path.join(self.enterprise_path, current_module, '__manifest__.py')
                if not os.path.exists(manifest_file):
                    manifest_file = os.path.join(self.odoo_path, current_module, '__manifest__.py')
            if not os.path.exists(manifest_file):
                if current_module == 'base' or not full_standard_list:
                    continue
                raise Exception("manifest (%s) does not exist", manifest_file)
            with open(manifest_file, encoding="utf-8") as f:
                manifest = ast.literal_eval(f.read())
            for dep in manifest.get('depends', ['base']):
                if not self.is_industry(dep) and dep not in other_dep:
                    other_dep.add(dep)
                    if full_standard_list:
                        to_check.append(dep)
                elif self.is_industry(dep) and dep not in industries:
                    to_check.append(dep)
                    industries.add(dep)
        return industries, other_dep

    def get_industry_dependencies(self, module_names: str):
        return self.get_dependencies(module_names)[0]

    def install_internal_dependencies(self, module_names: str, env):
        dependencies = self.get_dependencies(module_names)[1]
        modules = env['ir.module.module'].search([('name', 'in', list(dependencies))])
        return modules.button_immediate_install()

    def is_python_module(self, module: str):
        return os.path.exists(os.path.join(self.python_addons_path, module, '__manifest__.py'))

    def get_python_modules(self, module_names: str):
        """Return the python modules of the industries: the ones they depend on, and the bridges.
        """
        if not os.path.isdir(self.python_addons_path):
            return []
        dependencies = self.get_dependencies(module_names, full_standard_list=True)[1]
        python_modules = []
        for module in sorted(os.listdir(self.python_addons_path)):
            if not self.is_python_module(module):
                continue
            with open(os.path.join(self.python_addons_path, module, '__manifest__.py'), encoding='utf-8') as f:
                manifest = ast.literal_eval(f.read())
            is_bridge = manifest.get('auto_install') and set(manifest.get('depends', [])) <= dependencies
            if module in dependencies or is_bridge:
                python_modules.append(module)
        return python_modules

    def get_python_module_last_change(self, module: str):
        """Return the date of the last change of the files of a python module,
        in UTC like the write dates of the records.
        """
        last_change = 0
        for dirname, dirnames, filenames in os.walk(os.path.join(self.python_addons_path, module)):
            dirnames[:] = [name for name in dirnames if name != '__pycache__']
            for filename in filenames:
                last_change = max(last_change, os.path.getmtime(os.path.join(dirname, filename)))
        return datetime.fromtimestamp(last_change, UTC).replace(tzinfo=None)

    def update_python_modules(self, module_names: str, env):
        """Install the python modules of the industries, or upgrade them if they changed since their
        installation: the database of the internal dependencies is reused, it can predate them or have
        an older version.
        """
        if not (python_modules := self.get_python_modules(module_names)):
            return
        Module = env['ir.module.module']
        if Module.search_count([('name', 'in', python_modules)]) < len(python_modules):
            Module.update_list()  # modules added since the creation of the database
        modules = Module.search([('name', 'in', python_modules)])
        to_install = modules.filtered(lambda module: module.state == 'uninstalled')
        to_upgrade = modules.filtered(lambda module: (
            module.state == 'installed' and self.get_python_module_last_change(module.name) > module.write_date
        ))
        if to_install:
            to_install.button_immediate_install()
        if to_upgrade:
            to_upgrade.button_immediate_upgrade()

    def has_module_dependency(self, module_name: str, dependency_module_name: str):
        industries, other_dep = self.get_dependencies(module_name, full_standard_list=True)
        return dependency_module_name in (industries | other_dep)

    def get_industry_dependent_to_module(self, module):
        return [name for name in self.get_all_industries() if self.has_module_dependency(name, module)]
