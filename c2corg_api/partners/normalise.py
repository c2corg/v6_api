"""Normalisation of what the partner sites publish (design section 6)."""

import datetime
import html as html_lib
import math
import re
from collections.abc import Iterable
from zoneinfo import ZoneInfo

from c2corg_api.models.common import attributes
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

# What a partner says of a route, in the names and values of the c2c route model
# (c2corg_api/models/route.py): a flat dict, the stored `partner_routes.facts`
# and the fields of the API. The integers, in their bounds:
_FACT_INTS = {
    'elevation_min': (0, 9000),
    'elevation_max': (1, 9000),
    'height_diff_up': (0, 10000),
    'height_diff_access': (0, 10000),
    'mtb_height_diff_portages': (0, 10000),
    'route_length': (1, 2_000_000),  # metres
}
# c2c rating field -> its values
_FACT_RATINGS = {
    'global_rating': attributes.global_ratings,
    'engagement_rating': attributes.engagement_ratings,
    'rock_free_rating': attributes.climbing_ratings,
    'rock_required_rating': attributes.climbing_ratings,
    'ice_rating': attributes.ice_ratings,
    'mixed_rating': attributes.mixed_ratings,
    'hiking_rating': attributes.hiking_ratings,
    'snowshoe_rating': attributes.snowshoe_ratings,
    'via_ferrata_rating': attributes.via_ferrata_ratings,
    'mtb_up_rating': attributes.mtb_up_ratings,
    'mtb_down_rating': attributes.mtb_down_ratings,
    'ski_exposition': attributes.exposition_ratings,
}
# The keys a route fact can have, those the API serves first: the c2c fields. The
# others are `ski_rating_min` (c2c has one `ski_rating`, the hardest passage),
# `grades_raw`, `start` and `summits` (what a partner has and c2c has not).
ROUTE_FACT_FIELDS = (
    *_FACT_INTS,
    'orientations',
    'ski_rating',
    *_FACT_RATINGS,
)
_FACT_PLACES_MAX = 10


def _fact_int(value, low, high):
    number = to_int(value)
    return number if number is not None and low <= number <= high else None


def _fact_place(place):
    """Return `{name, elevation, lon, lat}` of a place (what it has), or None."""
    if not isinstance(place, dict):
        return None
    result = {}
    name = clean_text(place.get('name'), 120)
    if name:
        result['name'] = name
    elevation = _fact_int(place.get('elevation'), 0, 9000)
    if elevation is not None:
        result['elevation'] = elevation
    lon, lat = place.get('lon'), place.get('lat')
    if isinstance(lon, int | float) and isinstance(lat, int | float):
        lon, lat = round(lon, 5), round(lat, 5)
        if valid_lonlat(lon, lat):
            result['lon'], result['lat'] = lon, lat
    return result or None


def route_facts(facts):
    """Return the clean `HarvestedRoute.facts` of a dict, None when nothing is left.

    Keeps the keys it knows (`ROUTE_FACT_FIELDS`, `ski_rating_min` when there is
    a `ski_rating`, `grades_raw`, `start`, `summits`), each in its bounds or its
    c2c values. A grade of a scale c2c does not have (CAI hiking `EE`, MTB
    `MC+/BC/S0`) goes to `grades_raw`, as the partner writes it (`{partner key:
    raw grade}`, at most 8, 32 characters each).
    """
    if not isinstance(facts, dict):
        return None
    result = {}
    for key, (low, high) in _FACT_INTS.items():
        number = _fact_int(facts.get(key), low, high)
        if number is not None:
            result[key] = number
    found = orientations(facts.get('orientations'))
    if found:
        result['orientations'] = list(found)
    hardest = ski_rating(facts.get('ski_rating'))
    if hardest:
        result['ski_rating'] = hardest
        easiest = ski_rating(facts.get('ski_rating_min'))
        if easiest:
            result['ski_rating_min'] = easiest
    for field, values in _FACT_RATINGS.items():
        if facts.get(field) in values:
            result[field] = facts[field]
    raw = facts.get('grades_raw')
    if isinstance(raw, dict):
        raw = {
            str(key)[:40]: value.strip()[:32]
            for key, value in raw.items()
            if isinstance(value, str) and value.strip()
        }
        if raw:
            result['grades_raw'] = dict(list(raw.items())[:8])
    start = _fact_place(facts.get('start'))
    if start:
        result['start'] = start
    summits = [_fact_place(p) for p in (facts.get('summits') or ())]
    summits = [p for p in summits if p and p.get('name')]
    if summits:
        result['summits'] = summits[:_FACT_PLACES_MAX]
    return result or None


def route(external_id, title, url=None, facts=None):
    """Return a `HarvestedRoute`, or None without an id or a title.

    The title is cleaned (HTML, spaces), the id is stripped, the facts are
    checked (`route_facts`).
    """
    external_id = str(external_id).strip() if external_id is not None else ''
    title = clean_text(title, 300)
    if not external_id or len(external_id) > ROUTE_ID_MAX_LENGTH or not title:
        return None
    return HarvestedRoute(
        external_id=external_id,
        title=title,
        url=url or None,
        facts=route_facts(facts),
    )
