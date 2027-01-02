"""The past bulletins of Météo-France (BRA), from its open archive."""
# files.data.gouv.fr, since 2016-03-10 (Licence Ouverte 2.0, "Archive des
# bulletins avalanches" on data.gouv.fr): a directory by day of publication,
# xml/ and pdf/, a file by massif and publication
# (BELLEDONNE_20170210150106.xml). The XML changed over the seasons: it is
# brought to the one of today, then read by bra.py.

import re
from dataclasses import dataclass
from datetime import date, datetime

from c2corg_api.avalanche_bulletins.bra import InvalidBulletin, from_root, parse_xml
from c2corg_api.avalanche_bulletins.meteofrance import MASSIFS

URL = 'https://files.data.gouv.fr/meteofrance/data/BULLETIN/BRA'
# the first day a bulletin of the archive is valid for
FIRST_DAY = date(2016, 3, 11)

FILE = re.compile(r'href="[^"]*?([^"/]+_(\d{14}))\.xml"')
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
    pdf: str


def directory(day):
    """Return the address of the publications of a day."""
    return f'{URL}/{day:%Y/%m/%d}/xml/'


def files(day, html):
    """Return the publications listed by the page of the directory of a day."""
    found = {}
    for name, stamp in FILE.findall(html):
        base = f'{URL}/{day:%Y/%m/%d}'
        found[name] = File(
            massif=name.rpartition('_')[0],
            # the local time of Paris, as the day of the directory
            published=datetime.strptime(stamp, '%Y%m%d%H%M%S'),  # noqa: DTZ007
            xml=f'{base}/xml/{name}.xml',
            pdf=f'{base}/pdf/{name}.pdf',
        )
    return sorted(found.values(), key=lambda f: (f.massif, f.published))


def candidates(eve, same_day):
    """Return the publications that may be valid on a day.

    `eve`, `same_day`: the publications of the day before and of the day. A
    bulletin is published in the afternoon for the next day: the last one of
    the massif, which corrects those before (one of the morning if it is the
    only one). It may be amended the next morning. But some of the morning are
    drafts for the day after: only their content tells (`covers`).
    """
    last = {}
    for file in sorted(eve, key=lambda f: f.published):
        last[file.massif] = file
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
        bulletin['customData']['MeteoFrance']['archive'] = {
            'xml': file.xml,
            'pdf': file.pdf,
        }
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
