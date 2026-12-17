# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import fields


def ebox_date(value):
    """ :return: the date of an e-Box date or datetime string, or None """
    return fields.Date.to_date(value[:10]) if value else None


def ebox_localized(localized, lang='fr'):
    """ :param localized: e-Box LocalizedString ({'fr': ..., 'nl': ..., 'de': ...}), or None
    :param lang: 2-letter language code, falling back on French, Dutch then German
    """
    localized = localized or {}
    return localized.get(lang) or localized.get('fr') or localized.get('nl') or localized.get('de') or ""
