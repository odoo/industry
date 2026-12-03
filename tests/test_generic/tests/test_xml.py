# Part of Odoo. See LICENSE file for full copyright and licensing details.

import ast
import html
import json
import logging
import os
import pathlib
import polib
import re
import sys
from collections import defaultdict
from lxml import etree

from odoo.modules import get_module_path
from odoo.tools.mail import single_email_re
from .industry_case import IndustryCase, get_industry_path

sys.path.append(pathlib.Path(__file__).parent.parent.parent.parent.as_posix())
from utils import IndustryUtils

_logger = logging.getLogger(__name__)

MAX_FILE_SIZE = 100 * 1024 * 1024  # in megabytes

EXCLUDED_READONLY_FIELDS = {'lot_id', 'url', 'user_id', 'test_type_id'}

USELESS_FIELDS = {
    'account.analytic.account': ['company_id'],
    'account.analytic.plan': ['color'],
    'crm.lead': [
        'city', 'street', 'zip', 'state_id', 'country_id', 'email', 'email_from', 'mobile', 'contact_name',
        'partner_name', 'title', 'function', 'website', 'street2', 'phone', 'company_id'
    ],
    'crm.tag': ['color'],
    'hr.applicant': ['last_stage_id'],
    'hr.employee': ['company_id'],
    'ir.attachment': ['access_token'],
    'ir.model.fields': ['model'],
    'knowledge.article': ['article_member_ids'],
    'loyalty.reward': ['description'],
    'loyalty.rule': ['promo_barcode'],
    'maintenance.request': ['maintenance_team_id', 'owner_user_id'],
    'planning.role': ['color'],
    'planning.slot': ['access_token', 'allocated_hours'],
    'pos.config': ['module_pos_restaurant'],
    'pos.order': ['date_order', 'pos_reference', 'company_id', 'state', 'currency_id', 'last_order_preparation_change'],
    'pos.order.line': ['total_cost', 'company_id', 'full_product_name'],
    'product.attribute.value': ['color'],
    'product.template.attribute.value': ['color'],
    'project.tags': ['color'],
    'project.task': ['company_id'],
    'purchase.order': ['currency_id', 'state'],
    'purchase.order.line': ['date_planned', 'move_dest_ids', 'company_id'],
    'res.partner': ['tz'],
    'sale.order': [
        'access_token', 'date_order', 'health', 'origin', 'partner_invoice_id',
        'validity_date', 'warehouse_id', 'company_id'
    ],
    'sale.order.line': ['qty_delivered', 'company_id'],
    'sign.template': ['name'],
}

MODELS_WITH_USER_ID = (
    'crm.lead',
    'event.event',
    'knowledge.article.favorite',
    'project.project',
    'purchase.order',
    'sale.order',
)
MODELS_WITH_USER_ID_QUERY = " or ".join(f"@model='{model}'" for model in MODELS_WITH_USER_ID)

ALLOWED_PYTHON_FILES = (
    '__init__.py',
    '__manifest__.py',
)

ESCAPE_STUDIO_TEST = (
    'construction',
    'hair_salon',
    'textile_manufacturing',
)

FUNCTION_CONTEXT_DICT_WITHOUT_USER = {
    'sale.advance.payment.inv': 'create_invoices',
    'sale.order': '_create_invoices',
}

RISKY_FIELDS = (
    "domain",
    "context",
    "domain_force",
    "filter_domain",
    "filter_pre_domain",
)
RISKY_FIELDS_QUERY = " or ".join(f"@name='{field}'" for field in RISKY_FIELDS)

# https://www.odoo.com/contactus
ODOO_PHONE_NUMBERS = (
    '6506913277',  # +1 650 691 3277 (United States)
    '7162492880',  # +1 716 249 2880 (United States)
    '9293526366',  # +1 929 352 6366 (United States, former office)
    '22903490',  # +32 2 290 34 90 (Belgium)
    '26168002',  # +32 2 616 80 02 (Belgium)
    '33615430',  # +32 3 361 54 30 (Belgium)
    '81813700',  # +32 81 81 37 00 (Belgium, former number)
    '30138830190',  # +49 30 138 830 190 (Germany)
    '0299944460',  # +39 029 994 4460 (Italy)
    '207640404',  # +254 20 7640404 (Kenya)
    '20211452',  # +352 20 21 14 52 (Luxembourg)
    '911870700',  # +34 911 870 700 (Spain)
    '44987800',  # +971 4 498 7800 (United Arab Emirates)
    '428770103',  # +33 4 28 77 01 03 (France)
    '1150771930',  # +54 11 5077 1930 (Argentina)
    '4135424471',  # +55 41 3542 4471 (Brazil)
    '232783816',  # +56 2 3278 3816 (Chile)
    '15088900',  # +57 1 508 8900 (Colombia)
    '5550816564',  # +52 55 5081 6564 (Mexico)
    '17050298',  # +51 1 705 0298 (Peru)
    '958678959',  # +593 95 867 8959 (Ecuador)
    '26329300',  # +852 2632 9300 (Hong Kong)
    '7940500100',  # +91 79 4050 0100 (India)
    '2139732863',  # +62 21 3973 2863 (Indonesia)
    '416922428',  # +61 416 922 428 (Australia)
)
PHONE_NUMBER_RE = re.compile(r'[+(]?\d(?:[\d().\-/ ]|%20)*\d')
ODOO_EMAIL_RE = re.compile(r'[\w.+-]+@odoo\.com\b', re.IGNORECASE)
APPSTORE_VERSIONED_LINK_RE = re.compile(r'apps\.odoo\.com/(?:apps/)?modules/[^/\s"\'<>]+/[\w.-]+')

MODULE_PO_FILE_DICT = defaultdict()

MODELS_FOR_STUDIO = (
    "ir.actions.act_window",
    "ir.actions.server",
    "ir.model",
    "ir.model.fields",
)
MODELS_FOR_STUDIO_QUERY = " or ".join(f"@model='{model}'" for model in MODELS_FOR_STUDIO)

BAD_ATTRIBUTES = (
    "data-original-src",
    "data-original-id",
    "data-mimetype-before-conversion",
    "data-original-mimetype",
    "data-attachment-id",
)
BAD_ATTRIBUTES_QUERY = " | ".join(
    [f"//*[@{attr}]" for attr in BAD_ATTRIBUTES],
)

# Expand this when new fields that can have file paths are added when new files are added
# The purpose is to limit the search so that we don't have to check every single field in the XML files
# which would be very slow
URL_HOLDING_ATTRIBUTES = {
    "@src",
    "@file",
    "@style",
    "@name='body_arch'",
    "@name='description'",
    "@name='message_intro'",
    "@name='body_html'",
}
URL_HOLDING_ATTRIBUTES_QUERY = " or ".join(URL_HOLDING_ATTRIBUTES)

STATIC_ALLOWED_INPUTS = (
    "resourceCapacity",
)


def _has_valid_search(eval_string):
    clean_eval = html.unescape(eval_string).strip()
    try:
        tree = ast.parse(clean_eval, mode='eval')
    except SyntaxError:
        # If 'eval' fails (e.g. if there's an assignment), fall back to 'exec'
        try:
            tree = ast.parse(clean_eval)
        except SyntaxError:
            # Skip test for now
            return True
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == 'id':
            call_node = node.value
            if isinstance(call_node, ast.Call):
                func = call_node.func
                if (isinstance(func, ast.Attribute) and func.attr == 'search') or (
                    isinstance(func, ast.Name) and func.id == 'search'
                ):
                    return any(
                        kw.arg == 'limit' and isinstance(kw.value, ast.Constant) and kw.value.value == 1
                        for kw in call_node.keywords
                    )
    return True


def get_original_name_from_pot(module_name, model_name, xmlid, is_industry):
    if MODULE_PO_FILE_DICT.get(module_name):
        pot = MODULE_PO_FILE_DICT[module_name]
    else:
        if is_industry:
            module_path = pathlib.Path(get_industry_path() + module_name)
        else:
            module_path = get_module_path(module_name)
        if not module_path:
            return None
        pot_file_path = os.path.join(module_path, "i18n", f"{module_name}.pot")

        if not os.path.exists(pot_file_path):
            return None
        pot = polib.pofile(pot_file_path)
        MODULE_PO_FILE_DICT[module_name] = pot
    occurrence_target = f"model:{model_name},name:{xmlid}"

    return next(
        (entry.msgid for entry in pot if any(occ[0] == occurrence_target for occ in entry.occurrences)),
        None,
    )


class TestEnv(IndustryCase):

    def test_xml_files(self):
        for module in self.installed_modules:
            self._check_files_in_path(module)

    def _check_files_in_path(self, module):
        path = get_industry_path() + module
        is_studio_required = False
        has_main_company_record = False
        static_files = set()
        in_use_files = set()
        checked_records_with_user = {}
        manifest_content = None
        xml_files = {}
        with_demo = self.env['ir.module.module'].search_count([('demo', '=', True)], limit=1)
        manifest = ast.literal_eval(pathlib.Path(path, '__manifest__.py').read_text(encoding='utf-8'))
        # files loaded as data, wherever they are in the module
        data_files = set(manifest.get('data', []))
        # whether the data files create pricelists / enable the pricelist setting
        has_pricelist = False
        pricelist_setting_enabled = False
        for root, _dirs, files in os.walk(path):
            for file_name in files:     # File LOOP
                file_path = os.path.join(root, file_name)
                ext = os.path.splitext(file_path)[1].lower()
                if 'static/' in file_path and not any(p in file_path for p in ['src/js/', 'src/widget', 'src/scss', 'src/css', 'src/xml']):
                    static_files.add(os.path.relpath(file_path, start=get_industry_path()))
                if ext == '.json':
                    self._check_static_ids_in_dashboard_file(file_name, file_path, module)
                    continue
                elif ext not in ['.py', '.xml', '.html']:
                    continue
                if os.path.getsize(file_path) > MAX_FILE_SIZE:
                    raise "Max file size exceeded"
                encoded_content = pathlib.Path(file_path).read_bytes()
                decoded_content = encoded_content.decode('utf8')
                self._check_appstore_link_without_version(decoded_content, file_path)
                if ext == '.html':
                    continue
                if ext == '.py':
                    if file_name not in ALLOWED_PYTHON_FILES:
                        _logger.warning(
                            "Python file %s is not allowed in industry modules.",
                            file_name,
                        )
                    elif file_name == '__manifest__.py':
                        manifest_content = decoded_content
                    continue

                if root.split('/')[-1] == 'demo' and not with_demo:
                    continue
                try:
                    tree = etree.fromstring(encoded_content)
                except etree.XMLSyntaxError as e:
                    _logger.error("XML syntax error in file %s: %s", file_name, e)
                    return
                xml_files[os.path.relpath(file_path, path)] = (tree, decoded_content)

                self._check_xml_style(decoded_content, tree, module, file_name)
                self._check_odoo_contact_data(decoded_content, file_name)
                self._check_trigger_field_ids_is_set(tree, file_name)
                self._check_knowledge_article_is_locked(tree, file_name)
                checked_records_with_user = self._check_user_is_set(tree, checked_records_with_user)
                self._check_duplicate_records(tree, file_name)
                self._check_website_published_false(tree, file_name)
                self._check_static_files_usage_in_xml(tree, in_use_files)
                self._check_index_html_images(module)
                self._check_fields(tree, file_name)
                self._check_change_theme_method(tree, file_name)
                self._check_dates_are_relative(tree, file_name)
                self._check_static_values_in_inputs(tree, file_name)
                self._check_res_config_setting(tree)
                self._check_x_module_x_industry_settings(tree, file_name)
                self._check_context_to_stop_mail_sending(tree, file_name)
                self._check_text_based_xpath(tree, file_name)
                self._check_portal_login_is_email(tree, file_name)
                self._check_pos_session(tree, file_name)
                self._check_record_has_fields(tree, file_name)
                if root.split('/')[-1] == 'data':
                    self._check_view_active(tree, file_name)
                    self._check_is_published_false(tree, file_name)
                    self._check_base_records_update(tree, file_name, module)
                    self._check_name_override_on_external_record(tree, file_name, module)
                    if not is_studio_required and file_name != 'ir_module_module_dependency.xml':
                        is_studio_required = self._check_studio(tree, file_name)
                if os.path.relpath(file_path, path) in data_files:
                    has_pricelist |= bool(tree.xpath("//record[@model='product.pricelist']"))
                    pricelist_setting_enabled |= self._is_pricelist_setting_enabled(tree)
                if root.split('/')[-1] == 'demo':
                    has_main_company_record = has_main_company_record or self._check_main_company_inherit_is_present(tree, file_name, module)

        if not has_main_company_record and module in self.installed_industries and with_demo:
            _logger.warning(
                "The module %s does not contain an extension of main_company."
                "It should change the name and logo of the company to the industry ones.",
                module,
            )
        self._check_pricelist_setting(module, has_pricelist, pricelist_setting_enabled)
        self._check_res_partner_does_not_override_res_company(module, xml_files)

        if manifest_content is None:
            _logger.warning("No __manifest__.py found for module %s.", module)
            return
        all_dependencies = IndustryUtils().get_dependencies(module)[1]

        self._check_module_dependencies(manifest_content, is_studio_required, all_dependencies, escape_studio_test=module in ESCAPE_STUDIO_TEST)
        self._check_records_without_user_id(checked_records_with_user)
        if self.env['ir.module.module'].search_count([('demo', '=', True)], limit=1):
            in_use_files = {file.lstrip('/') for file in in_use_files}
            for file in static_files - in_use_files:
                if 'description' not in file:
                    _logger.warning("Unused static file: %s.", file)
            for file in in_use_files - static_files:
                _logger.warning("No reference found for this file: %s.", file)
            self._check_attachment_usage_in_xml(module, xml_files)

    def _is_pricelist_setting_enabled(self, root):
        return any(
            field.get('eval', field.text or '').strip() in ('1', 'True')
            for field in root.xpath("//record[@model='res.config.settings']/field[@name='group_product_pricelist']")
        )

    def _check_pricelist_setting(self, module, has_pricelist, pricelist_setting_enabled):
        """ Creating a pricelist while the pricelist feature is disabled leaves an
        active pricelist that gets archived as soon as the settings are saved.

        Pricelists of the data must be covered by the settings of the data, as the
        module can be installed without demo. """
        if has_pricelist and not pricelist_setting_enabled:
            _logger.warning(
                "The module %s creates pricelists in its data but does not enable "
                "`group_product_pricelist` in the settings of its data.",
                module,
            )

    def _check_static_files_usage_in_xml(self, root, in_use_files):
        for element in root.xpath("//*[" + URL_HOLDING_ATTRIBUTES_QUERY + "]"):
            # Check file and src attributes for references to static files
            file_names = {element.attrib.get(key) for key in ["file", "src"]}

            # Check text content and style attribute for references to static files
            for text in (element.text, element.attrib.get("style")):
                if text:
                    file_names.update(
                        re.findall(
                            r"url\((?:&quot;|['\"])?(/?[\w.-]+/static/[^'\")&?]+)",
                            text,
                        ),
                    )

            # Check raw src attributes for references to static files
            if element.text:
                file_names.update(re.findall(r'src="([^"]+)"', element.text))

            in_use_files.update(
                {
                    file
                    for file in file_names
                    if file and not file.startswith(('web', '/web', 'https', '/unsplash'))  # Drop false positives
                },
            )

    def _check_attachment_usage_in_xml(self, module, xml_files):
        """Warn about ir.attachment records that are never referenced in the module.

        An attachment is considered used when its xmlid appears as a reference
        (``ref="xmlid"``, ``ref('xmlid')``, ``%(xmlid)d``) or as a module-qualified
        xmlid (e.g. ``/web/image/module.xmlid``) in any XML file of the module.
        It is also considered used when its ``key`` is referenced through
        ``/web/image/<key>``, ``/web/content/<key>`` or
        ``/web_editor/image_shape/<key>/...``, since the website resolves
        those urls on the attachment ``key``.
        Records overriding an attachment of another module (e.g.
        ``id="other_module.xmlid"``) are skipped: their usage is checked in
        the module owning them.
        """
        candidates = []
        for file_name, (root, _content) in xml_files.items():
            for element in root.xpath("//record[@model='ir.attachment']"):
                element_id = element.get("id")
                if not element_id:
                    _logger.warning("Found ir.attachment record without an id in %s/%s.", module, file_name)
                    continue
                if element.xpath(
                    "field[@name='res_model'][normalize-space()]"
                    " and field[@name='res_id'][@ref or @eval or @search or normalize-space()]",
                ):
                    # This attachment is linked to a specific record, so it is not considered unused.
                    continue
                xmlid_module, _dot, xmlid = element_id.rpartition(".")
                if xmlid_module and xmlid_module != module:
                    # This record overrides an attachment of another module, which is responsible for using it.
                    continue
                key = element.xpath("string(field[@name='key'])").strip()
                candidates.append((element_id, xmlid, key, file_name))
        if not candidates:
            return

        # Scan the content once to collect every referenced xmlid and key.
        all_content = "\n".join(content for _tree, content in xml_files.values())
        escaped_module = re.escape(module)
        used_xmlids = set(re.findall(
            rf"""(?:\bref=["']|\bref\(\s*["']|%\()(?:{escaped_module}\.)?(\w+)""",
            all_content,
        ))
        used_xmlids.update(re.findall(rf"(?<![\w.]){escaped_module}\.(\w+)", all_content))

        used_keys = set()
        if keys := [key for _element_id, _xmlid, key, _file_name in candidates if key]:
            # Keys may contain '/' or '.', so match the known keys rather than a generic pattern.
            keys_re = "|".join(map(re.escape, keys))
            used_keys = set(re.findall(
                rf"/(?:web/image|web/content|(?:web|html)_editor/image_shape)/({keys_re})(?![\w.])",
                all_content,
            ))

        for element_id, xmlid, key, file_name in candidates:
            if xmlid not in used_xmlids and (not key or key not in used_keys):
                _logger.warning(
                    "Unused attachment %s defined in %s/%s.",
                    element_id,
                    module,
                    file_name,
                )

    def _check_static_ids_in_dashboard_file(self, filename, file_path, module):

        invalid_domain_rules = []

        def check_nodes(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    if key == "domain" and isinstance(value, list):
                        for domain_rule in value:
                            if not isinstance(domain_rule, (list, tuple)) or len(domain_rule) != 3:
                                continue
                            if (domain_rule[0].endswith(('id', 'ids'))) and \
                                ((isinstance(domain_rule[2], int) and not isinstance(domain_rule[2], bool)) or
                                (isinstance(domain_rule[2], list) and any(isinstance(val, int) for val in domain_rule[2]))):
                                invalid_domain_rules.append(domain_rule)
                    elif key == "context" and isinstance(value, dict):
                        for ctx_key, ctx_value in value.items():
                            if (ctx_key.endswith(('id', 'ids'))) and \
                                ((isinstance(ctx_value, int) and not isinstance(ctx_value, bool)) or
                                (isinstance(ctx_value, list) and any(isinstance(val, int) for val in ctx_value))):
                                invalid_domain_rules.append(domain_rule)
                    check_nodes(value)
            elif isinstance(node, list):
                for item in node:
                    check_nodes(item)

        with open(file_path, encoding="utf-8") as file:
            data = json.load(file)
            if all(key in data for key in ["sheets", "pivots", "lists"]):  # Proves this json is used as a dashboard
                check_nodes(data)

            if invalid_domain_rules:
                _logger.warning("Static ids were found for the domain rules %s in the file %s from %s."
                " Remove them by not using ids for the domain, or injecting the ids from a write function after loading the dashboard record.",
                invalid_domain_rules,
                filename,
                module
            )

    def _check_index_html_images(self, module):
        desc_path = os.path.join(get_industry_path(), module, "description", "index.html")
        if not os.path.isfile(desc_path):
            return

        decoded_content = pathlib.Path(desc_path).read_text(encoding="utf-8")
        for src in re.findall(r'<img[^>]+src=["\']([^"\']+)["\']', decoded_content):
            if "/web/image" in src:
                _logger.warning(
                    "index.html in module %s uses attachment-based image src: %s. "
                    "Please reference images directly from description/ folder instead.",
                    module,
                    src,
                )

    def _check_module_dependencies(self, s, need_studio, all_dependencies_list, escape_studio_test):
        if (first_line := s.split('\n')[0]) != '{':
            message = "First line of the manifest should be the sole symbol '{'. "
            if not first_line:
                message += "No need for an empty line."
            elif "coding" in first_line:
                message += "No need to specify the encoding since python3."
            else:
                message += "Got '%s'." % first_line
            _logger.warning(message)
        dependency_list = ast.literal_eval(s)['depends']
        if 'payment_demo' in dependency_list:
            _logger.warning(
                "'payment_demo' should not be in the dependencies. Instead, call "
                "'button_install' on 'base.module_payment_demo' in demo."
            )

        if escape_studio_test:
            # Exception for some edge cases with studio, checking by hand
            return

        base_automation = (
            'base_automation' in all_dependencies_list and 'sale_subscription' not in all_dependencies_list
        )
        studio_required = need_studio or base_automation
        studio_dependency = any(studio in all_dependencies_list for studio in ['web_studio', 'website_studio'])
        direct_studio_dependency = any(studio in dependency_list for studio in ['web_studio', 'website_studio'])
        if studio_required and not studio_dependency:
            _logger.warning("'web_studio' is missing in the dependencies.")
        elif not studio_required and direct_studio_dependency:
            _logger.warning("'web_studio' should not be in the dependencies.")

    def _check_studio(self, root, file_name):
        for record in root.xpath("//record[" + MODELS_FOR_STUDIO_QUERY + "]"):
            _logger.info("%s found in %s, needs studio", record.get('model'), file_name)
            return True

        for record in root.xpath(
            "//record[@model='ir.ui.view']"
            "[not(.//field[@name='website_id'])]",
        ):
            _logger.info("ir.ui.view found in %s, needs studio", file_name)
            return True
        return False

    def _check_xml_style(self, s, root, module, file_name):
        first_line = s.split('\n')[0]
        # Check if the first line of the XML file matches the expected XML declaration with UTF-8 encoding
        # \1, \2 are backreferences to the first and second captured groups (the quotes around version and encoding)
        if not re.fullmatch(r"""<\?xml version=(['"])1\.0\1 encoding=(['"])(?:UTF|utf)-8\2\?>""", first_line):
            _logger.warning(
                "XML files should begin with the following line: %s, but %s starts with %s",
                "<?xml version='1.0' encoding='UTF-8'?>",
                file_name,
                first_line,
            )

        elements = [
            value for element in root.iter() for attr in ['id', 'ref', 'src', 'data-original-src', 'name']
            if (value := element.get(attr)) and value.startswith(module + '.')
        ]
        if elements:
            _logger.warning(
                "Defining or referring to an xmlid with the current module name is useless, module name will be added automatically. "
                "Found occurence(s) of ' id=\"%s.ID' in %s: %s. "
                "This remark does not apply to 'env.ref(\"%s.ID\")' where it is required.",
                module, file_name, ', '.join(elements), module
            )
        elements = [value for element in root.iter() if (value := element.get('id')) and value.startswith('x_studio')]
        if elements:
            _logger.warning("Please remove 'studio' from 'x_studio' in %s.", ', '.join(elements))

        useless_attributes = [
            "context.get('studio')",
            "data-last-history-steps",
            "context=\"{'studio'",
        ]
        for attr in useless_attributes:
            if attr in s:
                _logger.warning("Please remove '%s' in %s.", attr, file_name)

        end_of_file = repr(s).split('\\')
        if 'n' not in end_of_file[-1] or len(end_of_file[-1]) > 2:
            _logger.warning(
                "It looks like you forgot to add an empty line at the end of %s.", file_name
            )
        elif 'n' in end_of_file[-2] and len(end_of_file[-2]) <= 2:
            _logger.warning(
                "One empty line at the end of %s is enough, please remove others.", file_name
            )

    def _check_x_module_x_industry_settings(self, root, file_name):
        """ `x_module_<name>` and `x_industry_<name>` boolean settings fields
        install the local module or the industry `<name>` when checked: make
        sure `<name>` is one, of the right kind. """
        IrModule = self.env['ir.module.module']
        for record in root.xpath("//record[@model='ir.model.fields']"):
            field_name = record.xpath("string(field[@name='name'])")
            if not field_name.startswith(('x_module_', 'x_industry_')):
                continue
            model = self.env.ref(record.xpath("string(field[@name='model_id']/@ref)"), raise_if_not_found=False)
            if not model or model.model != 'res.config.settings':
                continue
            ttype = record.xpath("string(field[@name='ttype'])")
            if ttype != 'boolean':
                _logger.warning("%s: the settings field %s must be a boolean, not a %s.", file_name, field_name, ttype)
            is_x_module = field_name.startswith('x_module_')
            name = field_name.removeprefix('x_module_' if is_x_module else 'x_industry_')
            is_industry = IndustryUtils().is_industry(name)
            is_module = not is_industry and bool(IrModule._get(name))
            if is_x_module and is_industry:
                _logger.warning("%s: %s is an industry, name the field x_industry_%s instead of %s.", file_name, name, name, field_name)
            elif is_x_module and not is_module:
                _logger.warning("%s: the settings field %s installs the module %s, which does not exist.", file_name, field_name, name)
            elif not is_x_module and is_module:
                _logger.warning("%s: %s is a module, not an industry, name the field x_module_%s instead of %s.", file_name, name, name, field_name)
            elif not is_x_module and not is_industry:
                _logger.warning("%s: the settings field %s installs the industry %s, which does not exist.", file_name, field_name, name)

    def _check_trigger_field_ids_is_set(self, root, file_name):
        ids = ", ".join(record.get('id') for record in root.xpath(
            "//record[@model='base.automation']"
            "[.//field[@name='trigger' and (text()='on_create_or_write' or contains(@eval, 'on_create_or_write'))]]"
            "[.//field[@name='filter_domain']]"
            "[not(.//field[@name='trigger_field_ids'])]",
        ))
        if ids:
            _logger.warning(
                "Automations missing trigger_field_ids definition (otherwise fields from filter_domain are used): %s",
                ids,
            )

    def _check_knowledge_article_is_locked(self, root, file_name):
        all_ids, locked_ids = set(), set()
        for record in root.xpath("//record[@model='knowledge.article']"):
            if record_id := record.get("id"):
                all_ids.add(record_id)
                if record.xpath(".//field[@name='is_locked']/@eval") in [["True"], ["1"]]:
                    locked_ids.add(record_id)
        ids = ", ".join(record_id for record_id in all_ids - locked_ids)
        if ids:
            _logger.warning(
                "Knowledge articles %s in %s should have 'is_locked' set to True.",
                ids,
                file_name,
            )

    def _check_is_published_false(self, root, file_name):
        ids = ", ".join(record.get('id') for record in root.xpath(
            "//record[not(@model='website.page')]"
            "[.//field[@name='is_published']/@eval='True']",
        ))
        if ids:
            _logger.warning(
                "Models %s in %s should not have 'is_published' set to True in data.",
                ids,
                file_name,
            )

    def _check_website_published_false(self, root, file_name):
        ids = ", ".join(record.get('id') for record in root.xpath(
            "//record[not(@model='website.controller.page')]"
            "[.//field[@name='website_published']/@eval='True']",
        ))
        if ids:
            _logger.warning(
                "Models %s in %s should not have 'website_published' set to True, 'is_published' is preferred in demo only.",
                ids,
                file_name,
            )

    def _check_duplicate_records(self, root, file_name):
        records = defaultdict(set)
        for record in root.xpath("//record"):
            record_id = record.get("id")
            model = record.get("model")
            fields_list = [
                (
                    field.get("name"),
                    field.getparent().get('id', field.getparent().tag),
                    field.get("position", None),
                    (
                        field.xpath("ancestor::page[1]")[0].get("name")
                        if field.xpath("ancestor::page[1]")
                        else None
                    ),
                )
                for field in record.xpath(".//field[not(ancestor::field[@name='arch'])]")
            ]
            fields = frozenset(fields_list)
            if len(fields_list) != len(fields):
                _logger.warning(
                    f"Duplicate field updates in record {record_id} of model {model} in {file_name}: {', '.join(field[0] for field in fields if fields_list.count(field) > 1)}"
                )
            record_key = (record_id, model)
            if fields & records[record_key] and model != 'pos.config':
                _logger.warning(
                    f"Duplicate record updates in {file_name}: {record_id} in model {model}"
                )
            records[record_key] |= fields

    def _check_record_has_fields(self, root, file_name):
        ids = ", ".join(record.get('id') for record in root.xpath("//record[not(.//field)]"))
        if ids:
            _logger.warning(
                "Records %s in %s have no fields defined.",
                ids,
                file_name,
            )

    def _check_fields(self, root, file_name):
        warned_records = set()
        for record in root.xpath("//record"):
            model_name = record.get('model')
            if not model_name:
                continue
            model = self.env.get(model_name)
            if model_name == "ir.model.fields":
                for ttype_element in record.xpath(".//field[@name='ttype'][text()='selection']"):
                    record_id = record.get('id')
                    if record_id in warned_records:
                        continue
                    if ttype_element.getparent().xpath(".//field[@name='selection']"):
                        _logger.warning(
                            "Inline selection values defined in %s. "
                            "Remove inline 'selection' field and define values in ir.model.fields.selection.",
                            record_id
                        )
                        warned_records.add(record_id)
            fields_set_in_record = {
                field.get('name') for field in record.xpath('.//field')
                if field.getparent().get('id', False) == record.get('id')  # nested record definitions
            }
            for field_name in fields_set_in_record:
                field = model._fields.get(field_name)
                useless = USELESS_FIELDS.get(model_name, [])
                if field_name in useless:
                    if field_name == 'company_id' and self.env['res.company'].search_count([]) > 1:
                        continue  # company_id only matters in a multi-company setup
                    if 'crm.lead' in self.env and model == self.env['crm.lead']:
                        if 'partner_id' in fields_set_in_record:
                            _logger.warning(
                                "Field '%s' in model 'crm.lead' is useless if a partner_id is set (file: %s). ",
                                field_name,
                                file_name,
                            )
                        continue
                    else:
                        _logger.warning(
                            "Field '%s' in model '%s' is useless and should not be set in XML data (file: %s). ",
                            field_name,
                            model_name,
                            file_name,
                        )
                        continue
                if field and field.compute and field.readonly and field_name not in EXCLUDED_READONLY_FIELDS:
                    _logger.warning(
                        "Field '%s' in model '%s' is a readonly computed field without inverse and should not be set "
                        "directly in XML data (file: %s). If you think this field should be maintained, please edit "
                        "the EXCLUDED_READONLY_FIELDS list in tests/test_generic/tests/test_xml.py",
                        field_name,
                        model_name,
                        file_name,
                    )
                    continue
                if field and field.related and field.readonly:
                    _logger.warning(
                        "Field '%s' in model '%s' is a readonly related field and should not be set directly in XML data (file: %s).",
                        field_name,
                        model_name,
                        file_name,
                    )
                    continue
                if not field and model_name != 'ir.ui.view':
                    _logger.warning("Field %s not defined for model %s", field_name, model_name)

            # Check if limit=1 is present in search([...]).id
            fields_with_eval = record.xpath(".//field[@eval]")
            for field in fields_with_eval:
                eval_val = field.get('eval')
                if not _has_valid_search(eval_val):
                    _logger.warning(
                        "Missing 'limit=1' in search() used with '.id' in XML eval.\n"
                        "File: %s | Model: %s | Record ID: %s | Field: %s\n"
                        "Eval: %s\n"
                        "Hint: For a single record, use `search([...], limit=1).id`; "
                        "for multiple records, use `search([...]).ids`",
                        file_name,
                        model_name,
                        record.get("id"),
                        field.get("name"),
                        eval_val,
                    )

        for function in root.xpath("//function"):
            # Check if limit=1 is present in search([...]).id
            values_with_eval = function.xpath(".//value[@eval]")
            for value in values_with_eval:
                eval_val = value.get('eval')
                if not _has_valid_search(eval_val):
                    _logger.warning(
                        "Missing 'limit=1' in search() used with '.id' in XML eval.\n"
                        "File: %s | Function name: %s model: %s\n"
                        "Eval: %s\n"
                        "Hint: For a single record, use `search([...], limit=1).id`; "
                        "for multiple records, use `search([...]).ids`",
                        file_name,
                        function.get("name"),
                        function.get("model"),
                        eval_val,
                    )

    def _check_view_active(self, root, file_name):
        ids = ", ".join(record.get('id') for record in root.xpath(
            "//record[@model='ir.ui.view']"
            "[not(.//field[@name='active']/@eval='True')]",
        ))
        if ids:
            _logger.warning(
                "You forgot to enforce active=True on ir.ui.view records (ids=[%s] in data/%s).",
                ids,
                file_name,
            )
        if file_name == 'knowledge_article.xml':
            return
        ids = ", ".join(template.get('id') for template in root.xpath("//template[not(@active='True')]"))
        if ids:
            _logger.warning(
                "You forgot to enforce active=True on templates (ids=[%s] in data/%s).",
                ids,
                file_name,
            )

    def _check_res_config_setting(self, root):
        if root.xpath("//record[@model='res.config.settings']/field[@name='account_price_include']"):
            _logger.warning("This setting needs extra care, see examples on how to deal with account_price_include.")
        field_names = ", ".join(field.get('name')[7:] for field in root.xpath("//record[@model='res.config.settings']/field[starts-with(@name, 'module_') and (@eval='True' or @eval='1')]"))
        if field_names:
            _logger.warning(
                "You should not install modules in res.config.settings data. "
                "Move %s installation to manifest instead", field_names,
            )

    def _check_user_is_set(self, root, previous_records):
        records = previous_records
        for record in root.xpath("//record[" + MODELS_WITH_USER_ID_QUERY + "]"):
            record_id = record.get('id')
            user_field = record.xpath(".//field[@name='user_id']")
            records[record_id] = records.get(record_id) or bool(user_field)
        return records

    def _check_records_without_user_id(self, records):
        ids = ", ".join(record for record, has_user in records.items() if not has_user)
        if ids:
            _logger.warning("You forgot to assign user_id(s) to the records with ids=[%s].", ids)

    def _check_change_theme_method(self, root, file_name):
        for record in root.xpath("//function[@name='button_immediate_install' and @model='ir.module.module']"):
            if 'theme' in record.get('eval', ''):
                _logger.warning(
                    "You should use button_choose_theme instead of button_immediate_install in %s.",
                    file_name,
                )
            else:
                _logger.warning(
                    "You should use button_install instead of button_immediate_install in %s.",
                    file_name,
                )

        if root.xpath("//function[@name='_theme_load' and @model='ir.module.module']"):
            _logger.warning(
                "You should use button_choose_theme instead of _theme_load in %s.",
                file_name,
            )

    def _check_dates_are_relative(self, root, file_name):
        RELATIVE_DATES = [
            'Time.',
            'time.',
            'time(',
        ]
        for record in root.xpath("//record[@model!='']"):
            model_name = record.get('model')
            model = self.env.get(model_name)
            record_id = record.get('id')
            # all fields whose parents had id equal to the record id
            for field in record.xpath(".//field[../@id=$record_id]", record_id=record_id):   # nested record definitions
                field_name = field.get('name')
                field_type = model._fields.get(field_name).type
                if field_type not in ('date', 'datetime'):
                    continue
                field_eval = field.get('eval')
                if not field_eval or not any(date in field_eval for date in RELATIVE_DATES):
                    _logger.warning(
                        "Date field '%s' in model '%s' is hard coded (file: %s). ",
                        field_name,
                        model_name,
                        file_name,
                    )

    def _check_static_values_in_inputs(self, root, file_name):
        if not root.xpath("//record[@model='ir.ui.view']"):
            return
        for tag in root.xpath("//input[@value] | //option[@value] | //input[@t-att-value] | //option[@t-att-value]"):
            value = tag.get("value") or tag.get("t-att-value")
            if not value or not (value.isdigit() or "request.env.ref" in value):
                continue
            name = tag.get("name")
            if name in STATIC_ALLOWED_INPUTS:
                continue
            line = getattr(tag, "sourceline", "?")
            _logger.warning(
                "Static or env-ref value '%s' found in <%s name='%s'> in %s (line %s). "
                "Avoid using static numbers or request.env.ref in value.",
                value,
                tag.tag,
                name or tag.get("id") or "",
                file_name,
                line,
            )

        for tag in root.xpath("//a[@href] | //a[@t-att-href]"):
            href = tag.get("href") or tag.get("t-att-href")
            if not href:
                continue
            if href.startswith(("tel:", "mailto:", "javascript:", "#", "http://", "https://")):
                continue
            if re.search(r"-\d+$", href) or "request.env.ref" in href:
                line = getattr(tag, "sourceline", "?")
                _logger.warning(
                    "Static or env-ref record link '%s' found in <a> in %s (line %s). "
                    "Avoid static ID or request.env.ref in href attribute.",
                    href,
                    file_name,
                    line,
                )

    def _check_context_to_stop_mail_sending(self, root, file_name):

        def log_warning(expected_context):
            _logger.warning(
                "Context should be used in file '%s' for model '%s' to prevent mail pollution when using %s function. "
                "Expected context: '%s'. Found context: %s",
                file_name,
                model_name,
                func_name,
                ', '.join(expected_context),
                function.get('context') or 'None'
            )

        models = ", ".join(user_field.getparent().get('model') for user_field in root.xpath("//record[@model='slide.channel']/field[@name='user_id' and (@eval or @ref)]")
            if (user_id := user_field.get('eval') or user_field.get('ref')) and user_id and user_id != 'False')

        if models:
            _logger.warning(
                "Remove or set user_id to False in file '%s' for models '%s' to prevent mail pollution.",
                file_name,
                models,
            )

        for function in root.xpath("//function"):
            func_name = function.get('name')
            model_name = function.get('model')
            raw_context = function.get('context', '{}')
            try:
                context_dict = ast.literal_eval(raw_context)
                context_dict.update(ast.literal_eval(root.get('context', '{}')))
            except (ValueError, SyntaxError):
                context_dict = {}
            if model_name == 'sale.order' and func_name == 'action_confirm':
                SaleOrder = self.env['sale.order']
                has_subscription = ('is_subscription' in SaleOrder._fields
                    and SaleOrder.search_count([('is_subscription', '=', True)]) > 0
                )
                if has_subscription:
                    expected_context = ['mail_auto_subscribe_no_notify', 'mail_notrack']
                    if not all(context in context_dict for context in expected_context):
                        log_warning(expected_context)

            if model_name in FUNCTION_CONTEXT_DICT_WITHOUT_USER and func_name == FUNCTION_CONTEXT_DICT_WITHOUT_USER.get(model_name):
                expected_context = ['mail_auto_subscribe_no_notify']
                if not all(context in context_dict for context in expected_context):
                    log_warning(expected_context)

            if func_name == 'write':
                for value in function.xpath(".//value"):
                    write_value = value.get('eval')
                    if not write_value or ('user_id' not in write_value and 'user_ids' not in write_value):
                        continue
                    expected_context = ['mail_auto_subscribe_no_notify']
                    if not all(context in context_dict for context in expected_context):
                        log_warning(expected_context)
                        break

    def _check_text_based_xpath(self, root, file_name):
        TEXT_XPATH_PATTERN = re.compile(r"text\(")
        expresions = "', '".join(expr for xpath_node in root.xpath("//xpath[@expr]") if (expr := xpath_node.get("expr")) and TEXT_XPATH_PATTERN.search(expr))
        if expresions:
            _logger.warning(
                "Text-dependent xpath detected in %s: exprs=['%s']."
                " Avoid using text-based conditions and use class/name/id attributes instead.",
                file_name,
                expresions,
            )

    def _check_odoo_contact_data(self, s, file_name):
        found = {match.group() for match in ODOO_EMAIL_RE.finditer(s)}
        for match in PHONE_NUMBER_RE.finditer(s):
            digits = re.sub(r'\D', '', match.group().replace('%20', ''))
            if any(digits.endswith(number) for number in ODOO_PHONE_NUMBERS):
                found.add(match.group())
        if found:
            _logger.warning(
                "Real Odoo phone numbers or emails found in %s: %s. Demo data must only use fake ones.",
                file_name,
                ', '.join(sorted(found)),
            )

    def _check_appstore_link_without_version(self, s, file_path):
        for link in APPSTORE_VERSIONED_LINK_RE.findall(s):
            _logger.warning(
                "%s in %s should not contain a version, as the latest one is used by default.",
                link,
                os.path.relpath(file_path, get_industry_path()),
            )

    def _check_portal_login_is_email(self, root, file_name):
        logins = ", ".join(login for login in root.xpath("//record[@model='res.users']/field[@name='login']/text()")
            if login and not single_email_re.match(login))
        if logins:
            _logger.error(
                "The logins %s in file %s is incorrect. You should use a valid email format as a login.",
                logins,
                file_name,
            )

    def _check_base_records_update(self, root, file_name, module):
        for record in root.xpath(".//record"):
            record_id = record.get('id')
            model = record.get('model')

            if not record_id:
                continue

            record_module = record_id.split('.')[0] if "." in record_id else module
            if record_module == module:
                continue

            for field in record.xpath(".//field[" + RISKY_FIELDS_QUERY + "]"):
                field_name = field.get('name')
                found = False
                if automation := self.env.ref(module + '.uninstall_hook_base_automation', raise_if_not_found=False):
                    for server_action in automation.action_server_ids:
                        if any(ref in server_action.code for ref in [f"env.ref('{record_id}', raise_if_not_found=False)", f"env.ref('{record_id}')"]):
                            found = True
                            break
                if not found:
                    _logger.warning(
                        "Module '%s' updates base record '%s' (model: %s) from module '%s' "
                        "in file '%s', modifying risky field '%s'. "
                        "Add 'uninstall_hook_base_automation' and 'server_action' to safely clean references on uninstall.",
                        module,
                        record_id,
                        model,
                        record_module,
                        file_name,
                        field_name,
                    )

    def _check_pos_session(self, root, file_name):
        ids = ", ".join(record.get('id') for record in root.xpath("//record[@model='pos.session'][not(field[@name='state']/text())]"))
        if ids:
            _logger.warning(
                "pos.session records with ids '%s' in file %s are not initialized. "
                "Please initialize the session properly by setting state='opened' or 'closed'",
                ids,
                file_name,
            )

    def _check_main_company_inherit_is_present(self, root, file_name, module):
        for company in root.xpath("//record[@model='res.company' and @id='base.main_company']"):
            company_logo = company.xpath(".//field[@name='logo']")
            if not company_logo:
                _logger.warning(
                    "The main company in the file %s of module %s should define a logo to use.",
                    file_name, module,
                )
            return True
        return False

    def _check_name_override_on_external_record(self, root, file_name, module):
        for record in root.xpath("//record"):
            record_id = record.get('id')
            record_model = record.get('model')
            record_module = record_id.split('.')[0] if "." in record_id else module

            if name_fields := record.xpath(".//field[@name='name']"):
                try:
                    context = ast.literal_eval(record.get('context', '{}'))
                except (ValueError, SyntaxError):
                    context = {}

                if context.get("skip_override_name_test", False):
                    continue

                overriding_name = name_fields[0].text
                standard_name = get_original_name_from_pot(record_module, record_model, record_id, (record_module in self.installed_modules))

                if overriding_name and standard_name and overriding_name.lower() != standard_name.lower():
                    _logger.warning(
                        "External record '%s' (model '%s', file '%s') overrides the 'name' field. "
                        "Translations for the overridden value will not be exported. Create a new record, "
                        "keep the original name, or acknowledge the override with "
                        "context=\"{'skip_override_name_test': True}\".",
                        record_id,
                        record_model,
                        file_name,
                    )

    # Overlap with useless_attributes in _check_xml_style, REMOVE
    def _check_useless_html_attributes(self, root, file_name):
        for element in root.xpath(BAD_ATTRIBUTES_QUERY):
            _logger.warning(
                "Useless HTML attribute '%s' found in <%s> in %s. "
                "Remove unnecessary attributes added by studio or other tools.",
                next(attr for attr in BAD_ATTRIBUTES if element.get(attr) is not None),
                element.tag,
                file_name,
            )

    def _check_res_partner_does_not_override_res_company(self, module, xml_files):
        """ Most fields of the main company are stored on its partner: when both
        `base.main_company` and `base.main_partner` set the same field, the record
        loaded last silently overwrites the value of the other one. """
        Company = self.env['res.company']
        # partner field -> company field linked to it
        linked_fields = {fname: fname for fname in Company._get_company_address_field_names()}
        for fname, field in Company._fields.items():
            if field.related and field.related.startswith('partner_id.') and field.related.count('.') == 1:
                linked_fields[field.related.split('.')[1]] = fname

        company_fields, partner_fields = {}, {}
        for file_name, (root, _content) in xml_files.items():
            for field in root.xpath("//record[@id='base.main_company']/field"):
                company_fields[field.get('name')] = file_name
            for field in root.xpath("//record[@id='base.main_partner']/field"):
                partner_fields[field.get('name')] = file_name

        for partner_field, partner_file in partner_fields.items():
            company_field = linked_fields.get(partner_field)
            if company_field in company_fields:
                _logger.warning(
                    "In module %s, the field '%s' of base.main_partner (%s) overwrites the field '%s' of "
                    "base.main_company (%s). Only set it on base.main_company.",
                    module, partner_field, partner_file, company_field, company_fields[company_field],
                )
