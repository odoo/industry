# Part of Odoo. See LICENSE file for full copyright and licensing details.
"""Read the publications of the legal persons in the Belgian Monitor (Moniteur belge / Belgisch Staatsblad).

There is no API: we parse the public search of www.ejustice.just.fgov.be (the page behind the "Belgian
Monitor" link of the CBE public search). The deeds filed by a company have their own PDF (/tsv_pdf/...),
the publications of the courts and administrations are a page of the PDF of the whole issue of the day
(/mopdf/...pdf#Page189).
"""
import re
from datetime import date

from lxml import html
from odoo.tools import remove_accents

BASE_URL = 'https://www.ejustice.just.fgov.be'
LIST_URL = f'{BASE_URL}/cgi_tsv/list.pl'

# Seconds between two requests.
REQUEST_INTERVAL = 2.0

# The "rubriques" of the publication form, in French, Dutch or German, upper-cased and without accents.
SCENARIO_PATTERNS = {
    # Director change, share transfer, purpose or name amendment (impacts UBO, engagement letter or AML)
    'change': [
        r'DEMISSIONS?', r'NOMINATIONS?', r'ONTSLAG(EN)?', r'BENOEMING(EN)?',
        r'ENTLASSUNG(EN)?', r'ERNENNUNG(EN)?', r'RUE?CKTRITTE?',
        r'CAPITAL', r'ACTIONS', r'KAPITAAL', r'AANDELEN', r'KAPITAL', r'AKTIEN',
        r'OBJET', r'DOEL', r'GEGENSTAND', r'DENOMINATION', r'BENAMING', r'GESELLSCHAFTSNAME',
    ],
    # Registered office transfer
    'office': [r'SIEGE SOCIAL', r'MAATSCHAPPELIJKE ZETEL', r'GESELLSCHAFTSSITZ'],
    # Bankruptcy, judicial dissolution or liquidation closure
    'legal_status': [
        r'RUBRIQUE FIN', r'RUBRIEK EINDE', r'RUBRIK ENDE', r'CESSATION', r'STOPZETTING', r'EINSTELLUNG',
        r'FAILLITE', r'FAILLISSEMENT', r'KONKURS',
        r'DISSOLUTION JUDICIAIRE', r'GERECHTELIJKE ONTBINDING', r'GERICHTLICHE AUFLOSUNG',
        r'CLOTURE DE (LA )?LIQUIDATION', r'(AF)?SLUITING (VAN DE )?VEREFFENING', r'ABSCHLUSS DER LIQUIDATION',
    ],
}
SCENARIO_REGEXES = {
    scenario: re.compile(r'\b(?:{})\b'.format('|'.join(patterns)))
    for scenario, patterns in SCENARIO_PATTERNS.items()
}
# The "address other than the registered office" rubrique is not a registered office transfer.
NOT_OFFICE_TRANSFER_REGEX = re.compile(
    r'\bADRESSES? AUTRES? QUE (LE )?SIEGE SOCIAL'
    r'|\bADRESS(EN)? ANDERS DAN (DE )?MAATSCHAPPELIJKE ZETEL'
    r'|\bADRESSEN? ANDERS ALS (DER |DEM )?GESELLSCHAFTSSITZ'
)
DATE_REFERENCE_REGEX = re.compile(r'^(\d{4}-\d{2}-\d{2})\s*/\s*(\d+)')
PDF_PAGE_REGEX = re.compile(r'^Page(\d+)$', re.IGNORECASE)
PAGE_REGEX = re.compile(r'[?&]page=(\d+)')


def get_scenarios(subject):
    """Return the scenarios of the task matrix of a publication: the baseline one (all the publications)
    and the ones matching its subject (e.g. "DEMISSIONS, NOMINATIONS - SIEGE SOCIAL")."""
    subject = NOT_OFFICE_TRANSFER_REGEX.sub(' ', ' '.join(remove_accents(subject or '').upper().split()))
    return {'baseline'} | {scenario for scenario, regex in SCENARIO_REGEXES.items() if regex.search(subject)}


def parse_publications(content):
    """Return the publications of a page of ``list.pl`` (newest first) and the number of pages.

    A publication is a dict with its ``date``, ``reference``, ``subject``, ``pdf_url`` (as linked by the
    page), ``file_url`` (the PDF to download) and ``page`` (its page in that PDF if it is a whole issue).
    The publications without PDF (e.g. the old ones, the mentions of annual accounts) are skipped.
    """
    tree = html.fromstring(content)
    publications = []
    for item in tree.xpath('//div[contains(concat(" ", normalize-space(@class), " "), " list-item ")]'):
        # The title link stops at the nested link to the PDF (invalid HTML): its lines are the address,
        # the enterprise number, the subject and "YYYY-MM-DD / number".
        titles = item.xpath('.//a[contains(@class, "list-item--title")]/text()')
        lines = [line for text in titles if (line := ' '.join(text.split()))]
        pdf_hrefs = item.xpath('.//a[contains(@href, "/tsv_pdf/") or contains(@href, "/mopdf/")]/@href')
        match = lines and DATE_REFERENCE_REGEX.match(lines[-1])
        if len(lines) < 2 or not match or not pdf_hrefs:
            continue
        pdf_url = BASE_URL + pdf_hrefs[0] if pdf_hrefs[0].startswith('/') else pdf_hrefs[0]
        file_url, _sep, fragment = pdf_url.partition('#')
        page_match = PDF_PAGE_REGEX.match(fragment)
        publications.append({
            'date': date.fromisoformat(match[1]),
            # a deed is identified by the name of its PDF (e.g. 26393763), a page of an issue by its number
            'reference': match[2] if page_match else file_url.rsplit('/', 1)[-1].removesuffix('.pdf'),
            'subject': lines[-2],
            'pdf_url': pdf_url,
            'file_url': file_url,
            'page': int(page_match[1]) if page_match else None,
        })
    hrefs = tree.xpath('//a[contains(@class, "pagination-last")]/@href')
    return publications, max([1, *(int(match[1]) for href in hrefs if (match := PAGE_REGEX.search(href)))])
