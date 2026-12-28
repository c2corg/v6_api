"""gulliver.it: the trip reports, read from the public pages of the site.

The mobile API of the site (`/wp-json/gulliver/mobile/*`) answers 403 since
December 2026, and its successor (`gulliver-internal/v1`) needs a secret. What
the pages of the site use is public:

- `front_page/comments?sorting=id|date`: the HTML fragment of the home page with
  the latest reports, by posting date (50) and by outing date (about 115); the
  link of each report ends with `/<yyyy>/<mm>/<dd>/<id>/`.
- the page of a report (that link): author, activity (`data-code`, the codes
  of the old API), region, texts, GPX track, and the route id (`postid-<id>`).
- the page of a route (the link without its date and id): title, region, start
  point, elevations, grades, and the list of EVERY report of the route with the
  GPX tracks (used by the backfill).

Discovery: both fragments, then the page of each report not seen yet, dated from
`since - LOOKBACK_DAYS`, newest first (at most MAX_REPORT_FETCHES a run, the
rest at the next run). Every report read is kept in the lookup cache as
`report:<id>`, so that a later run does not ask for it again, except for the
re-readings: a report is read again 1.5, 3, 8 and 25 days after its first
reading (REREAD_AFTER_DAYS), for the edits of its author and the GPX tracks
added later. Their schedule is the cursor of the source; the cache entry keeps
the time of the first reading, so that a run that failed after it (its cursor
lost, its lookups kept) does not cancel them. The date and link of a report are
those of its page: a corrected date still answers under the old link. The routes are
cached (`route:<id>`, the extracted fields only), at most MAX_ROUTE_FETCHES new
ones a run, those of the ski reports first. The job upserts: seeing a report
twice is harmless.

The free texts of a report (narrative, access, observations, snow, equipment)
go to `HarvestedOuting.texts` (stored, never served); a recording redacts them
(`REDACT_SELECTORS`). The first GPX track of a report ("Traccia GPX") gives
`gpx_url` (a link).
"""

import datetime
import logging
import re
from collections import Counter
from typing import ClassVar
from urllib.parse import urlsplit

from c2corg_api.partners import htmlparse, normalise, places
from c2corg_api.partners.adapter import ParseError
from c2corg_api.partners.lookups import LookupRequests
from c2corg_api.partners.model import (
    TEXT_MAX_LENGTH,
    FetchContext,
    FetchResult,
    HarvestedOuting,
    RateLimit,
)

log = logging.getLogger(__name__)

SITE = 'https://www.gulliver.it'
FRONT_PAGE_URL = f'{SITE}/wp-json/gulliver/front_page/comments'
# by posting date (also the late reports of older outings), by outing date
FRONT_PAGE_SORTINGS = ('id', 'date')
TIMEZONE = 'Europe/Rome'
MAX_REPORT_FETCHES = 80  # report pages per run
# days after the first reading of a report when it is read again
REREAD_AFTER_DAYS = (1.5, 3, 8, 25)
MAX_ROUTE_FETCHES = 30  # new route pages per run
# reports are taken this many days before `since`: a report posted late about
# an older outing is not lost (the job upserts)
LOOKBACK_DAYS = 7
GPX_HOSTS = frozenset({'www.gulliver.it', 'gulliver.it'})
FRONT_PAGE_LINK = 'a.btn-ghost[href*="/itinerari/"]'

# -- the selectors of the report and route pages
ACTIVITY = '#route-icon'
TITLE = 'h1'
BREADCRUMB = '.header-bg .breadcrumb a'
# report page
REPORT_AUTHOR = '.comment-header .heading-comment a[href*="/guser/"]'
REPORT_LINK = '.footer-comment a.js-copy'
FIELD_NAME = '.comment-content dl dt'
FIELD_VALUE = '.comment-content dl dd'
NARRATIVE = '.comment-content > div.italic p'
# the label of the field holding the track, the only field that is no text
GPX_LABEL = 'Traccia GPX'
# route page
FACT_NAME = '.sidebar-content dl dt'
FACT_VALUE = '.sidebar-content dl dd'
START_PLACE = '.sidebar-content a[href*="maps.google"]'
LISTED = 'div.review'
LISTED_LINK = 'div.review a.review-expand'
LISTED_AUTHOR = 'div.review .heading-comment a[href*="/guser/"]'
# a report alone (`FRAGMENT_HEADERS`): the block of its page with its texts
COMMENT = '.comment-content'
FRAGMENT_HEADERS = {'X-Request-Type': 'fetch'}

# the label of a route field -> its key (the one of the old API)
_LABELS = {
    'Dislivello (m)': 'drop',
    'Quota partenza (m)': 'alt_start',
    'Quota max/vetta (m)': 'alt_top',
    'Quota base via (m)': 'alt',
    'Dislivello avvicinamento (m)': 'drop_approach',
    'Sviluppo arrampicata (m)': 'len_m',
    'Lunghezza (km)': 'len_km',
    # a steep ski route has a second one, the ski exposure ('E2'): the first wins
    'Esposizione': 'exposure',
    'Difficoltà sciistica': 'grade_skimo',
    'Difficoltà tecnica': 'grade_skisteep',
    'Difficoltà salita': 'grade_mtb_up',
    'Difficoltà discesa': 'grade_mtb_down',
    'Difficoltà single trail': 'grade_mtb_single',
    'Grado massimo': 'grade_climb_max',
    'Grado minimo': 'grade_climb_min',
    'Difficoltà obbligatoria': 'grade_climb_req',
    'Impegno': 'grade_engage',
    'Difficoltà ghiaccio': 'grade_iceclimb',
    'Difficoltà misto': 'grade_iceclimb_mixte',
}
# 'Difficoltà' alone: the grade of the activity of the page
_GRADE_OF_ACTIVITY = {
    'hike': 'grade_hike',
    'snowshoe': 'grade_snowshoe',
    'mountain': 'grade_mountain',
    'ferrata': 'grade_ferrata',
}
_POSTID = re.compile(r'^postid-(\d+)$')
_COORDS = re.compile(r'[?&]q=(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)')

_INT = re.compile(r'^-?\d+$')
_REPORT_LINK = re.compile(r'/(\d{4})/(\d{2})/(\d{2})/(\d+)/?$')
_COUNTRY = re.compile(r'\(([A-Z]{2})\)\s*$')
# the exposure of a route, in Italian ("Varie", "Tutte": no orientation)
_EXPOSURES = {
    'nord': 'N',
    'nord-est': 'NE',
    'nordest': 'NE',
    'est': 'E',
    'sud-est': 'SE',
    'sudest': 'SE',
    'sud': 'S',
    'sud-ovest': 'SW',
    'sudovest': 'SW',
    'ovest': 'W',
    'nord-ovest': 'NW',
    'nordovest': 'NW',
}
_EXPOSURE_SEP = re.compile(r'\s*(?:[,;/]|\be\b)\s*')

_UNRESOLVED = object()  # in-run marker: this route could not be looked up


def _int(value):
    """Return an int or a string of digits as int, else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and _INT.match(value.strip()):
        return int(value.strip())
    return None


def _float(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _text(value):
    """Return the value if it is a non-empty string, else None."""
    return value if isinstance(value, str) and value.strip() else None


def _dict(value):
    return value if isinstance(value, dict) else {}


def title_from_slug(permalink):
    """Return a title from '.../itinerari/cima-bianca/2026/11/26/350636/'.

    The trailing date and id segments of a report link are skipped.
    """
    if not isinstance(permalink, str):
        return ''
    segments = [s for s in urlsplit(permalink).path.split('/') if s]
    while segments and segments[-1].isdigit():
        segments.pop()
    slug = segments[-1] if segments else ''
    if slug == 'itinerari':
        return ''
    text = normalise.clean_text(slug.replace('-', ' ').replace('_', ' '), 300)
    return text[:1].upper() + text[1:]


def route_page(permalink):
    """Return the page of the route of a report link, None if it is not one.

    A report is a WordPress comment of its route (`comment_post_ID`), its link
    the route page plus `/<yyyy>/<mm>/<dd>/<id>/`:
    '.../itinerari/cima-bianca/2026/11/26/350636/' -> '.../itinerari/cima-bianca/'.
    """
    if not isinstance(permalink, str):
        return None
    parts = urlsplit(permalink)
    match = _REPORT_LINK.search(parts.path)
    if not match or f'{parts.scheme}://{parts.netloc}' != SITE:
        return None
    path = parts.path[: match.start()]
    if not path.startswith('/itinerari/') or path.rstrip('/') == '/itinerari':
        return None
    return f'{SITE}{path.rstrip("/")}/'


def gpx_url(url):
    """Return the URL of a GPX track, if it is a sound one.

    https only, on gulliver.it, a `.gpx` path, at most 500 characters.
    """
    url = _text(url)
    if url is None:
        return None
    url = url.strip()
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme == 'https'
        and (parts.hostname or '').lower() in GPX_HOSTS
        and parts.path.lower().endswith('.gpx')
        and not parts.username
        and port is None
        and len(url) <= 500
    ):
        return url
    return None


def exposures(raw):
    """Return the orientations of 'Nord-Est', 'Sud, Ovest'...; () for Varie/Tutte."""
    text = _text(raw)
    if text is None:
        return ()
    result: list[str] = []
    for part in _EXPOSURE_SEP.split(text.strip().lower()):
        part = re.sub(r'\s*-\s*', '-', part.strip())
        found = _EXPOSURES.get(part)
        values = (found,) if found else normalise.orientations(part)
        for value in values:
            if value not in result:
                result.append(value)
    return tuple(result)


# the version of a cached route (`route:<id>`): an older entry has none of the
# route facts, it is read again (under the budget) the next time it is needed
ROUTE_VERSION = 2
# the fields of `meta.data` of a route that are read, whatever its activity
_DATA_KEYS = (
    'alt',  # the altitude of a crag, a via ferrata, an ice fall
    'alt_start',
    'alt_top',
    'drop',
    'drop_approach',
    'len_km',
    'len_m',
    'exposure',
    'grade_skimo',
    'grade_skisteep',
    'grade_hike',
    'grade_snowshoe',
    'grade_mtb_up',
    'grade_mtb_down',
    'grade_mtb_single',
    'grade_mountain',
    'grade_climb_max',
    'grade_climb_min',
    'grade_climb_req',
    'grade_ferrata',
    'grade_iceclimb',
    'grade_iceclimb_mixte',
    'grade_engage',
)
# the grades whose scale is c2c's, field of the c2c route -> the key of the route
_C2C_GRADES = {
    'global_rating': ('grade_mountain', 'grade_ferrata'),
    'rock_free_rating': ('grade_climb_max',),
    'rock_required_rating': ('grade_climb_req',),
    'ice_rating': ('grade_iceclimb',),
    'mixed_rating': ('grade_iceclimb_mixte',),
    'engagement_rating': ('grade_engage',),
}
# the grade shown as the rating of an outing that has no ski rating, in order
_RAW_GRADES = (
    ('grade_mtb_up', 'grade_mtb_down', 'grade_mtb_single'),
    ('grade_hike',),
    ('grade_snowshoe',),
    ('grade_mountain',),
    ('grade_ferrata',),
    ('grade_climb_max',),
    ('grade_iceclimb', 'grade_iceclimb_mixte'),
)


def _route_id(soup):
    """Return the WordPress id of the route of a page (`postid-<id>`), or None."""
    body = soup.find('body')
    for name in body.get('class', []) if body else []:
        match = _POSTID.match(name)
        if match:
            return int(match[1])
    return None


def _activity(soup):
    icon = soup.select_one(ACTIVITY)
    return _text(icon.get('data-code')) if icon else None


def _title(soup):
    return normalise.clean_text(htmlparse.text_of(soup.select_one(TITLE)), 300) or None


def _place(soup):
    """Return `(region, district)` of the breadcrumb of a page."""
    crumbs = [htmlparse.text_of(a) or None for a in soup.select(BREADCRUMB)]
    crumbs += [None, None]
    return crumbs[0], crumbs[1]


def _pairs(soup, selector):
    """Yield `(label, dd element)` for each `<dt>` matching `selector`."""
    for name in soup.select(selector):
        value = name.find_next_sibling('dd')
        if value is not None:
            yield htmlparse.text_of(name), value


def extract_route(page, route_id=None):
    """Return the dict to cache for a route page, None if it is not that route."""
    soup = htmlparse.parse(page) if isinstance(page, str) else page
    found = _route_id(soup)
    title = _title(soup)
    code = _activity(soup)
    if title is None or found is None or (route_id and found != int(route_id)):
        return None
    fields: dict[str, str] = {}
    for label, value in _pairs(soup, FACT_NAME):
        key = _LABELS.get(label)
        if label == 'Difficoltà':
            key = _GRADE_OF_ACTIVITY.get(str(code))
        text = _text(htmlparse.text_of(value))
        if key and text:
            fields.setdefault(key, text)
    place = soup.select_one(START_PLACE)
    coords = _COORDS.search(str(place.get('href', ''))) if place else None
    lat, lng = (_float(coords[1]), _float(coords[2])) if coords else (None, None)
    if not normalise.valid_lonlat(lng, lat):
        lat = lng = None
    region, district = _place(soup)
    top = _int(fields.get('alt_top'))
    return {
        'v': ROUTE_VERSION,
        'title': title,
        'region': region,
        'district': district,
        'lat': lat,
        'lng': lng,
        # 0 is "unknown" (a via ferrata or an ice fall has no top: `alt`)
        'alt_top': top if top and top > 0 else None,
        'drop': _int(fields.get('drop')),
        'exposure': fields.get('exposure'),
        'grade_skimo': fields.get('grade_skimo'),
        'grade_skisteep': fields.get('grade_skisteep'),
        'place_start': _text(htmlparse.text_of(place)),
        'data': {k: v for k, v in fields.items() if k in _DATA_KEYS},
    }


def _positive(value):
    number = _int(value)
    return number if number is not None and number > 0 else None


def route_facts(route):
    """Return the facts of a cached route, in c2c's vocabulary (see `normalise`).

    The elevations, height differences and length, the exposure as orientations,
    the grades whose scale is c2c's (`mountain`, `climb`, `ice` and `via
    ferrata` grades are written as in c2c) and the ski ones; the other grades
    (CAI hiking `EE`, MTB `MC+/BC/S0`, snowshoe `MR`) stay as written in
    `grades_raw`. The start is the start place with its altitude and point.
    """
    data = _dict(route.get('data'))
    top = route.get('alt_top')
    start_elevation = _positive(data.get('alt_start')) or _positive(data.get('alt'))
    length = _float(data.get('len_km'))
    length = round(length * 1000) if length else _positive(data.get('len_m'))
    ratings = {}
    for field, keys in _C2C_GRADES.items():
        grade = next((_text(data.get(k)) for k in keys if _text(data.get(k))), None)
        if grade:
            ratings[field] = (
                grade.strip().lower() if 'rock' in field else grade.strip().upper()
            )
    # a route that ends lower than it starts (a descent): the lowest is the min
    both = bool(top and start_elevation)
    return {
        'elevation_max': max(top, start_elevation) if both else top,
        'elevation_min': min(top, start_elevation) if both else None,
        'height_diff_up': _positive(route.get('drop')),
        'height_diff_access': _positive(data.get('drop_approach')),
        'route_length': length,
        'orientations': exposures(route.get('exposure')),
        **ratings,
        'grades_raw': {k: v for k, v in data.items() if k.startswith('grade_')},
        'start': {
            'name': route.get('place_start'),
            'elevation': start_elevation,
            'lon': route.get('lng'),
            'lat': route.get('lat'),
        },
    }


def raw_grade(route):
    """Return the grade of a route as written ('MC+/BC/S0'), None if it has none."""
    data = _dict(route.get('data'))
    for keys in _RAW_GRADES:
        grades = [data[k] for k in keys if data.get(k)]
        if grades:
            return '/'.join(grades)[:32]
    return None


def _texts(narrative, values):
    texts = {}

    def put(kind, value):
        text = normalise.clean_text(_text(value), TEXT_MAX_LENGTH)
        if text:
            texts[kind] = text

    put('narrative', narrative)
    put('access', values.get('Accesso stradale'))
    put('conditions', values.get('Osservazioni'))
    top = normalise.clean_text(values.get('Neve (parte superiore gita)'), 200)
    low = normalise.clean_text(values.get('Neve (parte inferiore gita)'), 200)
    put(
        'snow',
        '; '.join(p for p in (top and f'top: {top}', low and f'bottom: {low}') if p),
    )
    put('equipment', values.get('Equipaggiamento'))
    return texts or None


def _author(link):
    """Return the user name of a profile link ('.../guser/<name>/'), or None."""
    if link is None:
        return None
    segments = [s for s in urlsplit(str(link.get('href', ''))).path.split('/') if s]
    return segments[-1] if len(segments) > 1 else None


def _report_of_link(url):
    """Return `(report id, date)` of a report link; ValueError if it is not one."""
    match = _REPORT_LINK.search(urlsplit(str(url)).path)
    if not match:
        raise ValueError(f'not a report link: {url}')
    year, month, day, report_id = match.groups()
    return report_id, datetime.date(int(year), int(month), int(day))


def _comment(soup):
    """Return the texts, track and snow line of the block of a report."""
    values, track = {}, None
    for label, value in _pairs(soup, FIELD_NAME):
        if label != GPX_LABEL:  # a text may hold a link too
            values[label] = htmlparse.text_of(value)
        elif (gpx := value.select_one('a[href]')) is not None:
            track = track or gpx_url(gpx.get('href'))
    narrative = ' '.join(htmlparse.text_of(p) for p in soup.select(NARRATIVE))
    return {
        'gpx_url': track,
        'snow_alt': values.get('Quota neve (m)'),
        'texts': _texts(narrative, values),
    }


def extract_fragment(page, report_id):
    """Return the texts, track and snow line of a report asked alone.

    Raises ValueError when the answer is not the block of this report.
    """
    soup = htmlparse.parse(page)
    block = soup.select_one(COMMENT)
    if block is None or block.get('data-id') != report_id:
        raise ValueError('not the text of this report')
    return _comment(soup)


def extract_report(page, url):
    """Return the slim report of a report page (also its cache entry).

    Its date and link are those the page gives (`REPORT_LINK`), not those of
    `url`: after a corrected date, the old link still answers.
    Raises ValueError when the page is not the one of the report of `url`.
    """
    report_id = _report_of_link(url)[0]
    soup = htmlparse.parse(page)
    link = soup.select_one(REPORT_LINK)
    permalink = str(link.get('href', '')) if link else ''
    route_id = _route_id(soup)
    code = _activity(soup)
    if not permalink.startswith(f'{SITE}/') or route_id is None or code is None:
        raise ValueError('not the page of this report')
    shown, date = _report_of_link(permalink)
    if shown != report_id:
        raise ValueError('not the page of this report')
    region, district = _place(soup)
    return {
        'id': report_id,
        'date': f'{date.isoformat()} 00:00:00',
        'route_id': route_id,
        'permalink': permalink,
        'code': code,
        'author': _author(soup.select_one(REPORT_AUTHOR)),
        **_comment(soup),
        'route_title': _title(soup),
        'route_region': region,
        'route_district': district,
    }


def listed_reports(soup):
    """Return the slim reports listed on a route page: no texts, track, snow line.

    `extract_fragment` gives those, one report at a time.
    """
    route_id = _route_id(soup)
    code = _activity(soup)
    title = _title(soup)
    region, district = _place(soup)
    if route_id is None or code is None:
        raise ValueError('not a route page')
    reports = []
    for item in soup.select(LISTED):
        link = item.select_one('a.review-expand')
        try:
            url = str(link.get('href', '')) if link else ''
            report_id, date = _report_of_link(url)
        except ValueError:
            continue
        if not url.startswith(f'{SITE}/'):  # it is asked: never elsewhere
            continue
        author = _author(item.select_one('.heading-comment a[href*="/guser/"]'))
        reports.append(
            {
                'id': report_id,
                'date': f'{date.isoformat()} 00:00:00',
                'route_id': route_id,
                'permalink': url,
                'code': code,
                'author': author,
                'gpx_url': None,
                'snow_alt': None,
                'texts': None,
                'route_title': title,
                'route_region': region,
                'route_district': district,
            }
        )
    return reports


def front_page_reports(data):
    """Return `[(id, date, link), ...]` of the report links of a front page fragment."""
    content = data.get('content') if isinstance(data, dict) else None
    if not isinstance(content, str):
        raise ValueError('no content')
    found: dict[str, tuple[datetime.date, str]] = {}
    for link in htmlparse.parse(content).select(FRONT_PAGE_LINK):
        url = str(link.get('href', ''))
        try:
            report_id, date = _report_of_link(url)
        except ValueError:
            continue
        if url.startswith(f'{SITE}/'):
            found.setdefault(report_id, (date, url))
    return [(report_id, date, url) for report_id, (date, url) in found.items()]


def _country(region_name):
    """ISO code of a gulliver region: '... (FR)' -> 'FR', an Italian one -> 'IT'."""
    if not region_name:
        return None
    match = _COUNTRY.search(region_name)
    return match.group(1) if match else 'IT'


class GulliverAdapter:
    name = 'gulliver'
    site_name = 'gulliver.it'
    site_url = SITE
    required_secrets = ()
    # the licence of the GPX tracks of the reports (with their author and
    # the site as credit): the job reads them (partner_tracks), the API serves
    # them with it
    TRACK_LICENCE = 'CC BY-NC-ND'
    # 2 front page fragments + 80 reports + 30 routes = 112 at most
    rate = RateLimit(2.0, 112, 20)

    @staticmethod
    def route_url(route_id) -> str | None:
        """None: the id is a WordPress post id, with no page URL to build.

        The route page derived from the link of a report is stored with each
        outing instead (`route_page`).
        """
        return None

    # the pages of a route end with their slug, the front page like a report list
    ENDPOINTS: ClassVar[dict[str, str]] = {
        '/front_page/comments': 'front_page_comments',
        '/itinerari/*': 'route',
    }
    # file stem (endpoint) -> every JSON path read from it, checked by `python -m
    # c2corg_api.partners shapes` and the live tests, and the allow-list of what
    # a recording keeps
    REQUIRED_PATHS: ClassVar[dict[str, list[str]]] = {
        # an HTML fragment in a JSON string: trimmed to EMBEDDED_HTML
        'front_page_comments': ['content']
    }
    EMBEDDED_HTML: ClassVar[dict[str, dict[str, list[str]]]] = {
        'front_page_comments': {'content': [FRONT_PAGE_LINK]}
    }
    # a route page lists hundreds of reports: a recording keeps a few
    RECORD_LIMITS: ClassVar[dict[str, dict[str, int]]] = {'route': {LISTED: 2}}
    # the same for the HTML pages ('detail' is a report page)
    REQUIRED_SELECTORS: ClassVar[dict[str, list[str]]] = {
        'detail': [
            ACTIVITY,
            TITLE,
            BREADCRUMB,
            REPORT_AUTHOR,
            REPORT_LINK,
            FIELD_NAME,
            FIELD_VALUE,
            NARRATIVE,
        ],
        'route': [
            ACTIVITY,
            TITLE,
            BREADCRUMB,
            FACT_NAME,
            FACT_VALUE,
            START_PLACE,
            LISTED_LINK,
            LISTED_AUTHOR,
        ],
    }
    # see SkitourenportalAdapter.PSEUDONYMISE_SELECTORS
    PSEUDONYMISE_SELECTORS: ClassVar[dict[str, list[str]]] = {
        'detail': [REPORT_AUTHOR],
        'route': [LISTED_AUTHOR],
    }
    # the free texts: read and stored (never served), `[text N chars]` in a
    # recording
    REDACT_SELECTORS: ClassVar[dict[str, list[str]]] = {
        'detail': [
            NARRATIVE,
            # by label: a text may hold a link, as the track does
            '.comment-content dt:not(:-soup-contains("Quota neve"), '
            f':-soup-contains("{GPX_LABEL}")) + dd',
        ],
    }

    def fetch(self, ctx: FetchContext) -> FetchResult:
        result = FetchResult(outings=[], skipped=Counter())
        _Run(ctx, result).harvest()
        return result


class _Run:
    def __init__(self, ctx, result):
        self.ctx = ctx
        self.result = result
        self.floor = ctx.since - datetime.timedelta(days=LOOKBACK_DAYS)
        self.seen = set()
        self.routes = {}  # in-run: route id -> dict, or _UNRESOLVED
        self.route_fetches = 0
        self.report_fetches = 0
        self.requests = LookupRequests(ctx, result)
        self.pending = []  # (slim report, date) of the reports to turn into outings
        # report id -> [first reading (epoch s), re-readings done, link]
        self.rereads = {}

    def harvest(self):
        self.rereads = dict((self.ctx.cursor or {}).get('rereads') or {})
        self._discover()
        # the routes of the ski reports are looked up first: the budget of
        # route requests goes where the conditions matter most
        for report, _ in self.pending:
            mapped = normalise.map_activity('gulliver', report.get('code'))
            if mapped and 'skitouring' in mapped[0]:
                try:
                    self._route(report)
                except ValueError:
                    pass  # counted when its outing is built
        self._reread()
        self._build()
        self.result.cursor = {'rereads': self.rereads} if self.rereads else None

    def _build(self):
        for report, date in self.pending:
            try:
                outing = self._outing(report, date)
            except (KeyError, TypeError, ValueError, AttributeError) as e:
                self._item_error(report.get('id'), e)
                continue
            if outing is not None:
                self.result.outings.append(outing)

    def _item_error(self, report_id, error):
        self.result.item_errors += 1
        log.warning(
            'gulliver report %s: %s: %s', report_id, type(error).__name__, error
        )

    def _report(self, report):
        """Keep a slim report for its outing."""
        try:
            date = normalise.local_date(report['date'], TIMEZONE)
            if date < self.floor:
                self.result.skipped['too_old'] += 1
                return
            self.pending.append((report, date))
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            self._item_error(report.get('id'), e)

    # -- discovery ----------------------------------------------------------

    def _discover(self):
        listed = {}  # report id -> (date, link)
        for sorting in FRONT_PAGE_SORTINGS:
            listed.update(self._front_page(sorting))
        # newest first: what the budget leaves out is read at the next run
        for report_id in sorted(listed, key=int, reverse=True):
            date, url = listed[report_id]
            if date < self.floor:
                self.result.skipped['too_old'] += 1
                continue
            report = self._detail(report_id, url)
            if report is not None:
                self._report(report)

    def _front_page(self, sorting):
        """Return `{id: (date, link)}` of a fragment; ParseError if unusable."""
        response = self.ctx.transport.get(FRONT_PAGE_URL, params={'sorting': sorting})
        try:
            if response.status != 200:
                raise ValueError(f'HTTP {response.status}')
            reports = front_page_reports(response.json())
            if not reports:
                raise ValueError('no report link')
        except ValueError as e:
            raise ParseError(f'front page by {sorting}: {e}') from e
        return {report_id: (date, url) for report_id, date, url in reports}

    def _detail(self, report_id, url):
        """Return the slim report of a report page, from the cache if there."""
        key = f'report:{report_id}'
        cached = self.ctx.lookups.get(key)
        if cached is not None and cached.get('id'):
            # first read by a run that failed: the lookup was committed, the
            # cursor with its re-readings was not. A report whose re-readings
            # are all done (no more in `rereads`) is older than the last one
            first = cached.get('first_read')
            if (
                first is not None
                and report_id not in self.rereads
                and self.ctx.now.timestamp() - first < REREAD_AFTER_DAYS[-1] * 86400
            ):
                self.rereads[report_id] = [first, 0, cached['permalink']]
            return cached
        if cached is not None:
            return None
        if self.report_fetches >= MAX_REPORT_FETCHES or not self.requests.available:
            self.result.skipped['report_lookup_deferred'] += 1
            return None
        now = int(self.ctx.now.timestamp())
        try:
            report = self._read(report_id, url, now)
        except ValueError as e:  # not cached: a changed page must be seen
            self._item_error(report_id, e)
            return None
        if report is None:
            return None
        if report['id'] is None:  # removed since it was listed
            self.result.skipped['report_lookup_empty'] += 1
            return None
        self.rereads[report_id] = [now, 0, report['permalink']]
        return report

    def _read(self, report_id, url, first_read):
        """Read and cache the page of a report.

        Return the slim report, `{'id': None}` for a removed one, None when
        the site did not answer. ValueError: not the page expected.
        """
        self.report_fetches += 1
        response = self.requests.get(url)
        if response is None:
            return None
        if response.status == 404:
            report = {'id': None}
        elif response.status != 200:
            raise ValueError(f'HTTP {response.status}')
        else:
            report = extract_report(response.text(), url)
            report['first_read'] = first_read
        self.ctx.lookups.put(f'report:{report_id}', report)
        return report

    def _reread(self):
        """Read again the reports due for it, newest first, whatever their date.

        After the new reports, in what is left of MAX_REPORT_FETCHES.
        """
        now = self.ctx.now.timestamp()
        for report_id in sorted(self.rereads, key=int, reverse=True):
            first, done, url = self.rereads[report_id]
            # several may have passed during an outage: one reading for all
            passed = sum(now - first >= days * 86400 for days in REREAD_AFTER_DAYS)
            if passed <= done:
                continue
            if self.report_fetches >= MAX_REPORT_FETCHES or not self.requests.available:
                self.result.skipped['report_reread_deferred'] += 1
                continue
            try:
                report = self._read(report_id, url, first)
                if report is None:
                    continue  # the site did not answer: asked at the next run
                if report['id'] is None:  # removed: the stored outing stays
                    self.result.skipped['report_lookup_empty'] += 1
                    del self.rereads[report_id]
                    continue
                url = report['permalink']  # moves with a corrected date
                route = self._route(report)
                if route is None and (
                    self.route_fetches >= MAX_ROUTE_FETCHES
                    or not self.requests.available
                ):
                    continue  # its route was not asked for: all again next run
                # without its route the outing would replace a fuller one: a
                # route page that fails costs this re-reading
                if route is not None:
                    date = normalise.local_date(report['date'], TIMEZONE)
                    self.pending = [p for p in self.pending if p[0]['id'] != report_id]
                    self.pending.append((report, date))
            except ValueError as e:  # not asked again before the next one
                self._item_error(report_id, e)
            if passed == len(REREAD_AFTER_DAYS):
                del self.rereads[report_id]
            else:
                self.rereads[report_id] = [first, passed, url]

    # -- the outing ----------------------------------------------------------

    def _outing(self, report, date):
        code = report['code']
        mapped = normalise.map_activity('gulliver', code)
        if mapped is None:
            self.result.skipped[f'unmapped_activity:{code}'] += 1
            return None
        activities, steep = mapped
        permalink = _text(report['permalink'])
        if permalink is None or not permalink.startswith(f'{SITE}/'):
            raise ValueError('no permalink')
        route = self._route(report)
        if route is None:
            self.result.skipped['route_lookup_deferred'] += 1
            route = {}
        elif route.get('empty'):
            self.result.skipped['route_empty'] += 1
            route = {}
        region_name = route.get('region') or report.get('route_region')
        district = route.get('district') or report.get('route_district')
        region = ' - '.join(p for p in (region_name, district) if p)
        title = (
            normalise.clean_text(route.get('title'), 300)
            or normalise.clean_text(report.get('route_title'), 300)
            or title_from_slug(permalink)
            or report['id']
        )
        values = {
            'source': 'gulliver',
            'external_id': report['id'],
            'url': permalink,
            'title': title,
            'date': date,
            'activities': activities,
            'author': normalise.clean_text(report.get('author'), 100) or None,
            'lang': 'it',
            'region': normalise.clean_text(region, 200) or None,
            'country': _country(region_name),
            'source_activity': str(code).strip().lower(),
            'snow': self._snow(report.get('snow_alt')),
            # "Giradili (Punta) – Gullich": the summit is the head, put right
            'summit_name': places.reversed_summit(title),
            'elevation_max': route.get('alt_top'),
            'height_diff_up': route.get('drop'),
            'orientations': exposures(route.get('exposure')),
            'gpx_url': report.get('gpx_url'),
            'texts': report.get('texts') or None,
        }
        lat, lng = route.get('lat'), route.get('lng')
        if normalise.valid_lonlat(lng, lat):
            values.update(lon=lng, lat=lat, geom_quality='start')
        if 'skitouring' in activities:
            steep = self._ski_grade(route, values) or steep
        elif route:
            values['rating_raw'] = raw_grade(route)
        values['steep'] = steep
        facts = route_facts(route) if route.get('v') == ROUTE_VERSION else None
        if facts and values.get('ski_rating_min'):
            facts['ski_rating_min'] = values['ski_rating_min']
            facts['ski_rating'] = values['ski_rating_max']
        partner_route = normalise.route(
            _int(report['route_id']),
            values['title'] if values['title'] != report['id'] else None,
            url=route_page(permalink),
            facts=facts,
        )
        if partner_route is not None:
            values['routes'] = (partner_route,)
        return HarvestedOuting(**values)

    @staticmethod
    def _ski_grade(route, values):
        """Fill the ski rating of `values`; return whether it is steep skiing.

        `grade_skisteep` is a c2c-like ski rating ('4.1'); `grade_skimo` a
        Blachere grade ('MS', 'BSA', 'OS'...).
        """
        steep_grade = _text(route.get('grade_skisteep'))
        if steep_grade:
            values['rating_raw'] = steep_grade.strip()[:32]
            rating = normalise.ski_rating(steep_grade)
            if rating:
                values.update(
                    ski_rating_min=rating,
                    ski_rating_max=rating,
                    rating_system='c2c_ski',
                )
                return normalise.is_steep_ski(rating)
            return False
        grade = _text(route.get('grade_skimo'))
        if grade:
            values['rating_raw'] = grade.strip()[:32]
            parsed = normalise.blachere(grade)
            if parsed:
                low, high, grade_steep = parsed
                values.update(
                    ski_rating_min=low, ski_rating_max=high, rating_system='blachere'
                )
                return grade_steep
        return False

    @staticmethod
    def _snow(snow_alt):
        """Return the snow line (m); the snow qualities are texts (`texts`)."""
        line = _int(snow_alt)
        return {'line_m': line} if line is not None and 0 < line < 9000 else None

    def _route(self, report):
        """Return the route dict of a report, or None when it cannot be had now.

        An entry cached by an older version (no facts) is read again when the
        budget allows, and used as it is until then.
        """
        route_id = _int(report['route_id'])
        if route_id is None:
            raise ValueError('bad route id')
        if route_id in self.routes:
            found = self.routes[route_id]
            return None if found is _UNRESOLVED else found
        key = f'route:{route_id}'
        cached = self.ctx.lookups.get(key)
        if cached is not None and (
            cached.get('v') == ROUTE_VERSION or cached.get('empty')
        ):
            self.routes[route_id] = cached
            return cached
        url = route_page(report.get('permalink'))
        if (
            url is None
            or self.route_fetches >= MAX_ROUTE_FETCHES
            or not self.requests.available
        ):
            return cached  # not remembered: nothing was tried
        self.route_fetches += 1
        response = self.requests.get(url)
        if response is None:  # the site failed for it: asked again next run
            self.routes[route_id] = cached if cached is not None else _UNRESOLVED
            return cached
        route = None
        if response.status == 200:
            route = extract_route(response.text(), route_id)
        if route is None:
            log.info(
                'gulliver route %s: no usable page (%s)', route_id, response.status
            )
            self.routes[route_id] = cached if cached is not None else _UNRESOLVED
            return cached
        self.ctx.lookups.put(key, route)
        self.routes[route_id] = route
        return route
