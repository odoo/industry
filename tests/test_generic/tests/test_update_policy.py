# Part of Odoo. See LICENSE file for full copyright and licensing details.

import glob
import logging
import os
import re

from lxml import etree

from .industry_case import IndustryCase, get_industry_path

_logger = logging.getLogger(__name__)

MODELS_TO_UPDATE = {
    "base.automation",
    "ir.access",
    "ir.actions.act_window",
    "ir.actions.report",
    "ir.actions.server",
    "ir.cron",
    "ir.embedded.actions",
    "ir.model",
    "ir.model.fields",
    "ir.model.fields.selection",
    "ir.module.module",
    "ir.ui.menu",
    "ir.ui.view",
    "knowledge.article",
    "portal.entry",
    "res.groups",
    "template",
    "theme.utils",
    "website.assets",
    "website.controller.page",
}

MODELS_TO_FORCECREATE = MODELS_TO_UPDATE.union({
    "ir.default",
    "report.paperformat",
    "spreadsheet.dashboard",
    "spreadsheet.dashboard.group"
})

# records referenced in a server action, an automation or a computed field:
# they must be created again when missing, or records that we prefer not to
# create again
# TODO find a better approach than this hardcoded list
FORCECREATE_EXCEPTIONS = {
}

EXCLUDED_FOLDERS = ("images", "i18n", "static")

# ref('xmlid') in an eval,
# but not env.ref('xmlid') nor
# ref('xmlid', raise_if_not_found=False), which are safe
EVAL_REF_RE = re.compile(
    r"(?<![\w.])ref\(\s*['\"]([\w.]+)['\"](?!\s*,\s*(?:raise_if_not_found\s*=\s*)?False\b)",
)
# %(xmlid)d in an arch or a domain
ARCH_REF_RE = re.compile(r"%\(([\w.]+)\)d")
# env.ref('xmlid') or _xmlid_to_res_id('xmlid') in code, with its
# raise_if_not_found argument when it is given
CODE_REF_RE = re.compile(
    r"(\.ref|_xmlid_to_res_id)\(\s*['\"](\w+\.\w+)['\"]\s*(?:,\s*(?:raise_if_not_found\s*=\s*)?(\w+))?",
)


def iter_xml_files(modules):
    industry_path = get_industry_path()
    for module in modules:
        module_path = os.path.join(industry_path, module)
        folders = [entry.name for entry in os.scandir(module_path) if entry.is_dir() and entry.name not in EXCLUDED_FOLDERS]
        for directory in sorted(folders):
            for file_path in sorted(glob.glob(os.path.join(module_path, directory, "**", "*.xml"), recursive=True)):
                yield module, os.path.relpath(file_path, industry_path), etree.parse(file_path).getroot()


def iter_crashing_references(code):
    """ Yield the XML IDs that code gets with a call raising when the record
    is missing: env.ref() raises by default, _xmlid_to_res_id() does not. """
    for function, xmlid, raise_if_not_found in CODE_REF_RE.findall(code):
        if raise_if_not_found == "False":   # exception is bypassed, so no crash
            continue
        if function == ".ref" or raise_if_not_found == "True":
            yield xmlid
        # all other cases are safe: _xmlid_to_res_id() without raise_if_not_found argument


def is_noupdate(element):
    """ Whether the nearest 'noupdate' attribute around element is set """
    for parent in element.iterancestors():
        if "noupdate" in parent.attrib:
            return parent.attrib["noupdate"].strip().lower() in ("1", "true")
    return False


def iter_references(element):
    """ Yield (kind, xmlid) for each XML ID that element needs, where kind is
    'data' for a reference resolved when element is loaded, and 'code' for a
    reference resolved when the code in one of its fields runs. """
    for node in [element, *element.iterchildren("field", "value")]:
        if node.get("ref"):
            yield "data", node.get("ref")
        evaluated = node.get("eval") or ""
        for xmlid in [*EVAL_REF_RE.findall(evaluated), *iter_crashing_references(evaluated)]:
            yield "data", xmlid
        if node.tag != "field":
            continue
        content = (node.text or "") + "".join(etree.tostring(child, encoding="unicode") for child in node)
        for xmlid in ARCH_REF_RE.findall(content):
            yield "data", xmlid
        for xmlid in iter_crashing_references(content):
            yield "code", xmlid


class TestUpdatePolicy(IndustryCase):

    def test_update_policy(self):
        with_demo = self.env['ir.module.module'].search_count([('demo', '=', True)], limit=1)
        records = {}  # xmlid -> (model, in_features), for the data records
        references = []  # [(kind, xmlid, file_name, referrer)]
        for module, file_name, root in iter_xml_files(self.installed_modules):
            is_demo = file_name.split(os.sep)[1] == "demo"
            if not is_demo:
                self._check_update_status(root, file_name)
                self._collect_references(root, file_name, module, records, references)
            self._check_forcecreate(root, file_name, module, is_demo, with_demo)
        self._check_references(records, references)

    def _collect_references(self, root, file_name, module, records, references):
        in_features = file_name.split(os.sep)[1] == "features"
        for element in root.xpath("//record[@model!='knowledge.article'] | //function"):    # exclude knowledge articles
            if element.tag == "function":
                referrer = f"<function model=\"{element.get('model')}\" name=\"{element.get('name')}\">"
            else:
                record_id = element.get("id")
                referrer = record_id if "." in record_id else f"{module}.{record_id}"
                if referrer.startswith(module + "."):
                    records[referrer] = (element.get("model"), in_features)
            # noupdate data is only loaded at install: its references cannot fail afterwards
            noupdate = is_noupdate(element)
            for kind, xmlid in iter_references(element):
                xmlid = xmlid if "." in xmlid else f"{module}.{xmlid}"
                if xmlid != referrer and not (kind == "data" and noupdate):
                    references.append((kind, xmlid, file_name, referrer))

    def _check_references(self, records, references):
        """ Warn about references that fail once a user deletes an industry
        record (technical records of MODELS_TO_FORCECREATE are not checked):
        - code getting it with env.ref() crashes when it runs: forcecreate
          only brings the record back at the next update;
        - data loaded again on update and referencing it makes the update
          fail, unless the record is in 'features', which is always created
          again before its references are loaded.
        """
        for kind, xmlid, file_name, referrer in references:
            if xmlid not in records:
                continue
            model, in_features = records[xmlid]
            if model in MODELS_TO_FORCECREATE:
                continue
            if kind == "code":
                _logger.warning(
                    "The code of %s crashes once %s is deleted: use env.ref('%s', raise_if_not_found=False) "
                    "and handle a missing record in %s",
                    referrer,
                    xmlid,
                    xmlid,
                    file_name,
                )
            elif not in_features:
                _logger.warning(
                    "%s references %s and is loaded again on update: the update fails once %s is deleted, "
                    "in %s",
                    referrer,
                    xmlid,
                    xmlid,
                    file_name,
                )

    def _check_update_status(self, root, filename):
        for record in root.xpath("//record | //function | //template"):
            model = record.get("model") or record.tag
            noupdate = False
            parent = record.getparent()
            data_tag = False
            while parent is not None:  # Find nearest parent with 'noupdate' attribute (data tag or odoo header tag)
                if "noupdate" in parent.attrib:
                    if data_tag:
                        _logger.warning(
                            "Avoid setting 'noupdate' around an already existing 'data' tag in %s",
                            filename,
                        )
                    noupdate = noupdate or parent.attrib["noupdate"].strip().lower() in ("1", "true")
                if parent.tag == "data":
                    data_tag = True
                parent = parent.getparent()

            if model not in MODELS_TO_UPDATE and not noupdate:
                _logger.warning(
                    "Model %s should not be updated, please add 'noupdate=\"1\"' in the header of %s, or in a data tag around it.",
                    model,
                    filename,
                )
            elif model in MODELS_TO_UPDATE and noupdate:
                _logger.warning(
                    "Model %s should be updated, please remove 'noupdate=\"1\"' attribute tied to it in %s",
                    model,
                    filename,
                )

    def _check_forcecreate(self, root, file_name, module, is_demo=False, with_demo=False):
        # records in the 'features' folder are needed for the industry to work
        in_features = file_name.split(os.sep)[1] == "features"
        for record in root.xpath("//record | //template"):
            record_id = record.get("id")
            # external_xmlids of other modules only need a forcecreate and must exist
            if "." in record_id and not record_id.startswith(module + "."):
                if not record.get("forcecreate"):
                    _logger.warning(
                        "You should use forcecreate when using an external XML ID in %s: %s",
                        file_name,
                        record_id,
                    )
                if (with_demo or not is_demo) and not self.env.ref(record_id, raise_if_not_found=False):
                    _logger.warning(
                        "External XML ID %s does not exist, use a local XML ID instead in %s",
                        record_id,
                        file_name,
                    )
                continue
            if is_demo:  # only the previous check is relevant for demo data
                continue
            if (record_id if "." in record_id else f"{module}.{record_id}") in FORCECREATE_EXCEPTIONS:
                continue
            model = record.get("model") or record.tag
            forcecreate = record.get("forcecreate")
            should_forcecreate = in_features or model in MODELS_TO_FORCECREATE
            if should_forcecreate and forcecreate is not None:
                _logger.warning(
                    "Record %s should be created again when missing, 'forcecreate' attribute is useless in %s",
                    record_id,
                    file_name,
                )
            elif not should_forcecreate and (forcecreate or "").strip().lower() not in ("0", "false"):
                _logger.warning(
                    "Record %s should not be created again once deleted, please set 'forcecreate=\"0\"' on it in %s",
                    record_id,
                    file_name,
                )
