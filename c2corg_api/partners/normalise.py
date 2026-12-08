"""Normalisation of what the partner sites publish (design section 6)."""

import datetime
import html as html_lib
import math
import re
from collections.abc import Iterable
from zoneinfo import ZoneInfo

from c2corg_api.models.common.attributes import orientation_types, ski_ratings
from c2corg_api.partners.model import HarvestedRoute

# source -> source activity code -> (c2c activities, steep). The skitour
# activities are handled in its adapter (all skitouring, steep from the rating).
ACTIVITY_MAP: dict[str, dict[str, tuple[tuple[str, ...], bool]]] = {
    # the `term.code` of gulliver.it (all seen live on 2026-11-27). Not mapped:
    # `cycle` (road cycling) and `skinord` (Nordic skiing), which c2c has no
    # activity for: counted as `unmapped_activity:<code>`
    'gulliver': {
        'skimo': (('skitouring',), False),  # "Sci Alpinismo"
        'skisteep': (('skitouring',), True),  # "Sci Ripido": steep skiing
        'snowshoe': (('snowshoeing',), False),  # "Ciaspole"
        'hike': (('hiking',), False),  # "Escursionismo"
        'climb': (('rock_climbing',), False),  # multi-pitch "Arrampicata"
        'crag': (('rock_climbing',), False),  # "Falesia": single pitches
        'mountain': (('mountain_climbing',), False),  # "Alpinismo"
        'iceclimb': (('ice_climbing',), False),  # "Cascate di ghiaccio"
        'ferrata': (('via_ferrata',), False),
        'mtb': (('mountain_biking',), False),
    },
    # the sports of bivouak.net (bit of `data-sport`): there is no climbing,
    # alpinism or ice sport on the site
    'bivouak': {
        'ski': (('skitouring',), False),  # steep from the rating
        'rando': (('hiking',), False),  # "Rando / Trail"
        'raquettes': (('snowshoeing',), False),
        'vtt': (('mountain_biking',), False),
        'parapente': (('paragliding',), False),
    },
    # gipfelbuch.ch: the "Routenart" (the label of the activity icon);
    # canyoning and "Anderer Routentyp" have no c2c activity: not mapped
    'gipfelbuch': {
        'skitour': (('skitouring',), False),
        'freeride': (('skitouring',), False),
        'schneeschuhtour': (('snowshoeing',), False),
        'wanderung': (('hiking',), False),
        'klettertour': (('rock_climbing',), False),
        'eisklettern': (('ice_climbing',), False),
        'klettersteig': (('via_ferrata',), False),
        'hochtour': (('mountain_climbing',), False),
        'bike': (('mountain_biking',), False),
    },
    # on-ice.it: the report types (`type=` of the links, named by the menu of
    # the site). "Ghiaccio e misto" is alpinism; its ice falls are told by
    # their title in the adapter
    'onice': {
        'scialpinismo': (('skitouring',), False),  # 1; steep from the grade
        'escursionismo': (('hiking',), False),  # 2
        'roccia': (('rock_climbing',), False),  # 3
        'ghiaccio_misto': (('mountain_climbing',), False),  # 4
        'mtb': (('mountain_biking',), False),  # 6
    },
}

# Blachere grade -> (min, max) c2c ski ratings
BLACHERE = {'MS': ('1.1', '2.3'), 'BS': ('2.1', '3.3'), 'OS': ('4.1', '5.6')}

_BLACHERE_RE = re.compile(r'^(MS|BS|OS)A?$')
_STEEP_FROM = ski_ratings.index('4.1')
_BLOCK_TAGS = re.compile(r'</?(?:br|p|div|li|ul|ol|tr|td|h[1-6])\b[^>]*>', re.I)
_TAGS = re.compile(r'<[^>]*>')
_SPACES = re.compile(r'\s+')
_ORIENTATION_SEP = re.compile(r'[-/\s,;]+')


def map_activity(source, code):
    """Return `(activities, steep)` for a source activity code, or None."""
    if not isinstance(code, str):
        return None
    return ACTIVITY_MAP.get(source, {}).get(code.strip().lower())


def ski_rating(value):
    """Return the value as a c2c ski rating ('4.1'), or None if it is not one."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text if text in ski_ratings else None


def blachere(raw):
    """Parse a Blachere grade: `(min, max, steep)` c2c ratings, or None.

    The `A` suffix (alpine variant) is accepted, the case is ignored.
    """
    if not isinstance(raw, str):
        return None
    match = _BLACHERE_RE.match(raw.strip().upper())
    if not match:
        return None
    grade = match.group(1)
    low, high = BLACHERE[grade]
    return low, high, grade == 'OS'


def is_steep_ski(min_rating):
    """Whether a ski rating is steep skiing (4.1 and above)."""
    rating = ski_rating(min_rating)
    return rating is not None and ski_ratings.index(rating) >= _STEEP_FROM


def orientations(raw) -> tuple[str, ...]:
    """Return the orientations of 'N-NE', 'ne/e', ['S', 'SW']..., in order."""
    if raw is None:
        return ()
    if isinstance(raw, str):
        parts = _ORIENTATION_SEP.split(raw.strip().upper())
    elif isinstance(raw, Iterable):
        parts = [str(part).strip().upper() for part in raw]
    else:
        return ()
    result: list[str] = []
    for part in parts:
        if part in orientation_types and part not in result:
            result.append(part)
    return tuple(result)


def clean_text(html, max_len):
    """Strip tags, unescape entities, collapse spaces, truncate with '…'."""
    if html is None:
        return ''
    text = _BLOCK_TAGS.sub(' ', str(html))
    text = _TAGS.sub('', text)
    text = html_lib.unescape(text)
    text = _SPACES.sub(' ', text.replace('\xa0', ' ')).strip()
    if len(text) > max_len:
        text = text[: max(max_len - 1, 0)].rstrip() + '…'
    return text[:max_len] if max_len < 1 else text


def valid_lonlat(lon, lat) -> bool:
    """Whether the WGS 84 coordinates are usable (no NaN, range, (0, 0))."""
    for value in (lon, lat):
        if isinstance(value, bool) or not isinstance(value, int | float):
            return False
        if not math.isfinite(value):
            return False
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        return False
    return not (lon == 0 and lat == 0)


def local_date(value, tz) -> datetime.date:
    """Return the local date of an epoch or a datetime in the time zone `tz`.

    Strings are accepted as the APIs send them: digits are an epoch
    ('1764000000'), anything else an ISO date or datetime ('2026-11-23',
    '2026-11-23 10:15:00', '2026-11-23T09:15:00Z'). A naive datetime is
    taken to be local already. Raises TypeError or ValueError otherwise.
    """
    zone = ZoneInfo(tz) if isinstance(tz, str) else tz
    if isinstance(value, str):
        text = value.strip()
        value = (
            int(text)
            if text.lstrip('-').isdigit()
            else datetime.datetime.fromisoformat(text)
        )
    if isinstance(value, datetime.datetime):
        if value.tzinfo is None:
            return value.date()
        return value.astimezone(zone).date()
    if isinstance(value, datetime.date):
        return value
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError(f'not an epoch or a datetime: {value!r}')
    return datetime.datetime.fromtimestamp(value, zone).date()


def to_int(value):
    """Convert numbers and numeric strings to int; None if not numeric."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        value = value.strip()
        try:
            return int(value)
        except ValueError:
            try:
                value = float(value)
            except ValueError:
                return None
    if isinstance(value, float):
        return round(value) if math.isfinite(value) else None
    return None


ROUTE_ID_MAX_LENGTH = 128


def route(
    external_id,
    title,
    url=None,
    summit_name=None,
    elevation_max=None,
    lon=None,
    lat=None,
    start_lon=None,
    start_lat=None,
    lang=None,
):
    """Return a `HarvestedRoute`, or None without an id or a title.

    The title and the summit are cleaned (HTML, spaces), the id is stripped;
    unusable coordinates are dropped, as is an elevation that is not plausible.
    `lon` / `lat` are the summit (quality 'summit'), `start_*` the start.
    """
    external_id = str(external_id).strip() if external_id is not None else ''
    title = clean_text(title, 300)
    if not external_id or len(external_id) > ROUTE_ID_MAX_LENGTH or not title:
        return None
    elevation = to_int(elevation_max)
    if not valid_lonlat(lon, lat):
        lon = lat = None
    if not valid_lonlat(start_lon, start_lat):
        start_lon = start_lat = None
    return HarvestedRoute(
        external_id=external_id,
        title=title,
        url=url or None,
        summit_name=clean_text(summit_name, 200) or None,
        elevation_max=elevation if elevation and 0 < elevation < 9000 else None,
        lon=lon,
        lat=lat,
        start_lon=start_lon,
        start_lat=start_lat,
        lang=lang,
        geom_quality='summit' if lon is not None else 'none',
    )
