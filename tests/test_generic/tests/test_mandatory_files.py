# Part of Odoo. See LICENSE file for full copyright and licensing details.

import logging
import os
from pathlib import Path
import re
import io

from odoo.tools.translate import trans_export

from .industry_case import IndustryCase, get_industry_path

_logger = logging.getLogger(__name__)


class FileTest(IndustryCase):

    def test_required_files(self):
        for module in self.installed_modules:
            translation_file = Path(get_industry_path() + module + '/i18n/' + module + '.pot')
            is_translated = translation_file.exists() and "module: " + module in translation_file.read_text(encoding="utf-8")

            required_files = {
                'index html file': '/static/description/index.html',
                'init': '/__init__.py',
            }
            if module in self.installed_industries:
                required_files.update({
                    'icon': '/static/description/icon.png',
                    'icon-high': '/static/description/icon_hi.png',
                    'icon-svg': '/static/description/icon.svg',
                    'image': '/images/main.png',
                })
            for f, path in required_files.items():
                if not os.path.isfile(get_industry_path() + module + path):
                    _logger.warning("Missing %s at %s", f, module + path)

            weblate_config = Path(get_industry_path() + '.weblate.json').read_text(encoding="utf-8")
            module_in_weblate = re.search(module, weblate_config)
            if is_translated and module_in_weblate:
                # module is translated and in weblate, all good
                continue

            with io.BytesIO() as buffer:
                needs_translation = False
                trans_export(False, self.installed_modules, buffer, 'po', self.env)
                if f"module: {module}" in buffer.getvalue().decode("utf-8"):
                    needs_translation = True

                if not module_in_weblate and needs_translation:
                    _logger.error("Missing module in .weblate.json")
                    continue
                if module_in_weblate and not needs_translation:
                    _logger.warning("Remove module in .weblate.json")
                    continue
