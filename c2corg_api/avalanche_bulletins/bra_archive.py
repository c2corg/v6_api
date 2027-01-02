"""The past bulletins of Météo-France (BRA), from its open archive."""
# files.data.gouv.fr, since 2016-03-10 (Licence Ouverte 2.0, "Archive des
# bulletins avalanches" on data.gouv.fr): a directory by day of publication,
# xml/ and pdf/, a file by massif and publication
# (BELLEDONNE_20170210150106.xml). The XML changed over the seasons: it is
# brought to the one of today, then read by bra.py.

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from urllib.parse import unquote

from c2corg_api.avalanche_bulletins.bra import (
    PARIS,
    InvalidBulletin,
    from_root,
    parse_xml,
)
from c2corg_api.avalanche_bulletins.meteofrance import MASSIFS

URL = 'https://files.data.gouv.fr/meteofrance/data/BULLETIN/BRA'
# the first day a bulletin of the archive is valid for
FIRST_DAY = date(2016, 3, 11)
# a note of spring is valid for three days at most, as far as seen
NOTE_DAYS = 4

FILE = re.compile(r'href="[^"]*?([^"/]+_\d{14})\.(xml|pdf)"')
NOT_LETTERS = re.compile(r'[^A-Z]')
DOUBLED = re.compile(r'(.)\1')
# between an XML and its PDF, at most
PDF_GAP = timedelta(minutes=30)
# 2016-03-25T14:38:52.1190355Z, until spring 2016
FRACTION = re.compile(r'(\.\d{6})\d*Z$')

REGION_IDS = frozenset(f'FR-{massif:02d}' for massif in MASSIFS)

# the wind directions were in English until spring 2023
FRENCH_WINDS = {'SW': 'SO', 'W': 'O', 'NW': 'NO'}


@dataclass(frozen=True)
class File:
    """A publication of the archive: its massif (a name) and its two files."""

    massif: str
    published: datetime
    xml: str
    # none found in the archive
    pdf: str | None


def directory(day, kind='xml'):
    """Return the address of the publications of a day."""
    return f'{URL}/{day:%Y/%m/%d}/{kind}/'


def files(day, xml_page, pdf_page=''):
    """Return the publications listed by the pages of the directories of a day."""
    pdfs = _listed(pdf_page, 'pdf')
    names = _listed(xml_page, 'xml')
    found = []
    for name in names:
        pdf = _pdf_of(name, names, pdfs)
        found.append(
            File(
                massif=_massif(name),
                published=_stamp(name),
                xml=f'{directory(day)}{name}.xml',
                pdf=f'{directory(day, "pdf")}{pdf}.pdf' if pdf else None,
            )
        )
    return sorted(found, key=lambda f: (f.massif, f.published))


def _listed(page, kind):
    return sorted({name for name, found in FILE.findall(page) if found == kind})


def _stamp(name, zone=PARIS):
    # the local time of Paris, as the day of the directory
    stamp = datetime.strptime(name[-14:], '%Y%m%d%H%M%S').replace(tzinfo=zone)
    return stamp.astimezone(PARIS).replace(tzinfo=None)


def _pdf_of(name, names, pdfs):
    # the same name until spring 2023. Since: the massif spelled otherwise, and
    # the time in UTC, a few minutes apart (Aspe%20Ossau_20231125151521:
    # ASPE-OSSAU_20231125141639)
    if name in pdfs:
        return name
    massif = _letters(_massif(name))
    of_massif = [pdf for pdf in pdfs if _letters(_massif(pdf)) == massif]
    # one of each that day: a pair, though some times are an hour apart
    if len(of_massif) == 1 and [_letters(_massif(n)) for n in names].count(massif) == 1:
        return of_massif[0]
    near = [(abs(_stamp(pdf, UTC) - _stamp(name)), pdf) for pdf in of_massif]
    gap, pdf = min(near, default=(None, None))
    return pdf if near and gap <= PDF_GAP else None


def _massif(name):
    return name.rpartition('_')[0]


def _letters(massif):
    # Embrunnais%20Parpaillon, EMBRUNAIS-PARPAILLON: EMBRUNAISPARPAILON
    massif = unquote(massif).upper().replace('(MASSIF)', '')
    return DOUBLED.sub(r'\1', NOT_LETTERS.sub('', massif))


def candidates(before, same_day):
    """Return the publications that may be valid on a day.

    `before`: the publications of each of the days before, the nearest first
    (NOTE_DAYS); `same_day`: those of the day. A bulletin is published in the
    afternoon for the next day: the last one of the massif, which corrects those
    before. Without any the day before, a note of several days may still be
    valid: the last one. It may be amended the morning of the day. But some of
    the morning are drafts for the day after: only their content tells.
    """
    last = {}
    for files_of_day in before:
        nearest = {}
        for file in sorted(files_of_day, key=lambda f: f.published):
            nearest[_letters(file.massif)] = file
        last = {**nearest, **last}
    morning = [f for f in same_day if f.published.hour < 12]
    return sorted([*last.values(), *morning], key=lambda f: (f.published, f.massif))


def bulletins(xml, file):
    """Return the CAAML bulletins of a file of the archive.

    None for Andorra, and for a few files published empty.

    `customData.MeteoFrance.archive` holds its addresses: it tells an imported
    bulletin from a harvested one, and where its PDF is.
    """
    root = parse_xml(xml)
    # an envelope, from December 2018 to spring 2023
    if root.tag == 'Bulletins':
        root = root.find('BULLETINS_NEIGE_AVALANCHE')
        if root is None:
            # <Bulletins nombre="0">: published empty
            return []
    # not an empty answer, as for the API: a file that is listed has a bulletin
    if root is None or root.tag != 'BULLETINS_NEIGE_AVALANCHE':
        raise InvalidBulletin('no BULLETINS_NEIGE_AVALANCHE')
    _modernize(root)
    found = from_root(root)['bulletins']
    for bulletin in found:
        if not bulletin.get('tendency'):
            bulletin.update(_tendency(root))
        archive = {'xml': file.xml, **({'pdf': file.pdf} if file.pdf else {})}
        bulletin['customData']['MeteoFrance']['archive'] = archive
    return [b for b in found if b['regions'][0]['regionID'] in REGION_IDS]


def _modernize(root):
    # the attributes of today, from those of the former files
    if not root.get('DATEVALIDITE') and root.get('DATEECHEANCE'):
        root.set('DATEVALIDITE', root.get('DATEECHEANCE'))
    if root.get('DATEDIFFUSION'):
        root.set('DATEDIFFUSION', FRACTION.sub(r'\1Z', root.get('DATEDIFFUSION')))
    for day in root.iter('NEIGE24H'):
        if day.get('SS24Min') is None:
            # the snow in one or two sectors of the massif (SECTEURSS1,
            # SECTEURSS2), negative without: their range
            sectors = [_int(day.get(name)) for name in ('SS241', 'SS242')]
            sectors = [s for s in sectors if s is not None and s >= 0]
            if sectors:
                day.set('SS24Min', str(min(sectors)))
                day.set('SS24Max', str(max(sectors)))
    for forecast in root.findall('METEO/ECHEANCE'):
        for name in ('DD1', 'DD2'):
            if forecast.get(name) in FRENCH_WINDS:
                forecast.set(name, FRENCH_WINDS[forecast.get(name)])


def _tendency(root):
    # until spring 2023: an arrow for each of the two next days, drawn in the
    # PDF up (1, 2), level (0) or down (-1, -2), in place of a danger
    arrow = root.find('TENDANCES/TENDANCE')
    value = _int(arrow.get('VALEUR')) if arrow is not None else None
    if value is None:
        return {}
    kind = 'increasing' if value > 0 else 'decreasing' if value < 0 else 'steady'
    return {'tendency': [{'tendencyType': kind}]}


def _int(value):
    try:
        return int(value or '')
    except ValueError:
        return None
