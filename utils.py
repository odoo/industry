# Part of Odoo. See LICENSE file for full copyright and licensing details.
import ast
import os
import pathlib
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile


class IndustryUtils:
    def __init__(self):
        self.industry_path = pathlib.Path(__file__).parent
        self.odoo_path = os.path.join(self.industry_path / '../odoo/addons/')
        self.enterprise_path = os.path.join(self.industry_path / '../enterprise/')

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

    def get_python_modules(self, module_names: str):
        """Return the bridges of the industries: the python modules of `addons` auto-installed with
        dependencies of the industries (whatever their countries).
        """
        dependencies = self.get_dependencies(module_names)[1]
        python_modules = []
        for manifest_file in sorted(self.industry_path.glob('addons/*/__manifest__.py')):
            manifest = ast.literal_eval(manifest_file.read_text(encoding='utf-8'))
            if manifest.get('auto_install') and set(manifest.get('depends', [])) <= dependencies:
                python_modules.append(manifest_file.parent.name)
        return python_modules

    def has_module_dependency(self, module_name: str, dependency_module_name: str):
        industries, other_dep = self.get_dependencies(module_name, full_standard_list=True)
        return dependency_module_name in (industries | other_dep)

    def get_industry_dependent_to_module(self, module):
        return [name for name in self.get_all_industries() if self.has_module_dependency(name, module)]
