"""skitour.fr: the `/api/sorties` listing (design sections 5 and 6).

Only the structured fields are read. `cond` (conditions), `recit`, `photos`
and the participants are under a licence that forbids reusing them out of
context, so they are never looked at; nor is `encoded` (the polyline of the
outing: its GPX file is the track).

The real format (recorded 2026-11-25): every value is a string, even the ids,
the altitudes and the coordinates. `date` is an epoch at 00:00 Paris time,
`auteur` is `{id, pseudo}`, `massif` `{id, nom}`, `sommets` a list (or null) of
`{id, sommet, altitude, lat, lng}` (all the summits and passes of the outing:
`HarvestedOuting.places`), `depart` the start point
`{id, depart, altitude_dep, lat, lng}` (its start place), `orientation` one of N,
NE... or `T` (all) or empty, `dif_ski` a c2c ski rating ("2.1") or empty. `skiabilite`
(1 to 5) is a skier level, not a route rating: not read. `topos` is the list
(or null) of the topos (routes of the topo-guide, CC BY-SA) the outing is linked
to, `{id, nom}`: they give the outing its routes (`HarvestedOuting.routes`).
The topos themselves are read a page of `/api/topos` (100 of them, topo-guide data,
CC BY-SA) a run, from the first page on, cycling: each is kept in the lookup
cache (`topo:<id>`) and gives the route of an outing its facts (`topo_facts`:
orientation, height difference, ski rating, exposure, start).
`gpx` is the link (`/sorties/gpx/<id>.gpx`, only when the author attached a
file) of the GPX file of the outing: `gpx_url`, read by the tracks phase
(`TRACK_LICENCE`). Do not ask for `g=1`: it filters the listing to the outings
that have a file.
"""

import logging
import re
from collections import Counter
from typing import Any, ClassVar
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from c2corg_api.models.common import attributes
from c2corg_api.partners import normalise
from c2corg_api.partners.adapter import (
    ParseError,
    SourceBlocked,
    SourceDown,
    require_secrets,
)
from c2corg_api.partners.model import (
    FetchContext,
    FetchResult,
    HarvestedOuting,
    HarvestedPlace,
    RateLimit,
)

log = logging.getLogger(__name__)

SITE_URL = 'https://skitour.fr'
API_URL = 'https://skitour.fr/api/sorties'
OUTING_URL = 'https://skitour.fr/sorties/{}'
TOPO_URL = 'https://skitour.fr/topos/{}'
TOPOS_URL = 'https://skitour.fr/api/topos'
TOPOS_PAGE_SIZE = 100  # the listing gives 100 topos a page, newest first
TIMEZONE = 'Europe/Paris'
GPX_HOSTS = ('skitour.fr', 'www.skitour.fr')
GPX_URL_MAX_LENGTH = 500  # partner_outings.gpx_url

# massif name -> country, for the massifs wholly in one country. The massifs that
# straddle a border (Mont Blanc, Alpes Grees N, Alpes Cozie, Mercantour - Alpes
# Maritimes Italiennes, Cerces - Thabor - Mont Cenis...) and any unknown massif
# give no country: the job then resolves the area from the coordinates.
MASSIF_COUNTRY = {
    'Alpes Vaudoises': 'CH',
    'Bauges': 'FR',
    'Beaufortain': 'FR',
    'Belledonne': 'FR',
    'Bornes - Aravis': 'FR',
    'Chartreuse': 'FR',
    'Ecrins': 'FR',
    'Grandes Rousses - Arves': 'FR',
    'Haut Giffre - Aiguilles Rouges': 'FR',
    'Lauzière - Cheval Noir': 'FR',
    'Préalpes de Digne': 'FR',
    'Vanoise': 'FR',
    'Vercors': 'FR',
}

# skitour answers HTTP 200 with `{"ERROR": "<message>"}` (observed:
# "NO API KEY", "INVALID API KEY"). A message about the key, the rights or a
# quota means the site refuses us (SourceBlocked, status 'blocked': someone has
# to fix or renew the key). Any other message is an answer we do not know:
# ParseError (status 'failing'), with the message.
_REFUSAL = re.compile(
    r'\b(api|key|cle|clef|auth\w*|token|quota|limit\w*|forbidden|denied|'
    r'unauthori[sz]ed|rate|too many|expired|disabled|banned|blocked)\b',
    re.IGNORECASE,
)


class SkitourAdapter:
    name: ClassVar[str] = 'skitour'
    site_name: ClassVar[str] = 'skitour.fr'
    site_url: ClassVar[str] = 'https://skitour.fr'
    required_secrets: ClassVar[tuple[str, ...]] = ('SKITOUR_API_KEY',)
    # the API allows 60 requests/min and 1000/day
    rate: ClassVar[RateLimit] = RateLimit(1.1, 10, 20)
    # The GPX files of the outings are personal data of their authors, under
    # CC BY-NC-ND (skitour.fr/api): stored for display, credited and linked, never
    # modified (the display simplification of `partners.gpx` aside). Having a
    # licence is what gives the adapter the tracks phase (jobs/partner_tracks.py).
    TRACK_LICENCE: ClassVar[str] = 'CC BY-NC-ND'

    # file stem (endpoint) -> EVERY JSON path read from it (`[]` = list items).
    # Checked by `python -m c2corg_api.partners shapes` and the live tests, and
    # the allow-list of what a recording keeps: the licensed texts and photos
    # (`cond`, `recit`, `photos`, `participants`...) are never listed, so never
    # written.
    REQUIRED_PATHS: ClassVar[dict[str, list[str]]] = {
        'sorties': [
            '[].id',
            '[].titre',
            '[].date',
            '[].auteur.pseudo',
            '[].massif.nom',
            '[].sommets[].sommet',
            '[].sommets[].altitude',
            '[].sommets[].lat',
            '[].sommets[].lng',
            '[].depart.lat',
            '[].depart.lng',
            '[].gpx',
            '[].orientation',
            '[].denivele',
            '[].dif_ski',
            '[].topos[].id',
            '[].topos[].nom',
        ]
    }

    # the listing of the topos: read when the key allows it, a failure of this
    # request never fails a run
    OPTIONAL_PATHS: ClassVar[dict[str, list[str]]] = {
        'topos': [
            '[].id',
            '[].orientation',
            '[].denivele',
            '[].dif_ski',
            '[].expo',
            '[].difficulte',
            '[].depart.nom',
            '[].depart.altitude',
            '[].depart.latlon',
        ]
    }

    # JSON paths holding a partner user's identity: a recording replaces them by
    # "user1", "user2"... (public repository: no real identity in a fixture).
    PSEUDONYMISE_PATHS: ClassVar[dict[str, list[str]]] = {
        'sorties': ['[].auteur.pseudo']
    }

    PAGE_SIZE: ClassVar[int] = 200
    CRAWL_TOPOS: ClassVar[bool] = True  # one request a run: see `_crawl_topos`
    MAX_DAYS: ClassVar[int] = 31

    @staticmethod
    def route_url(route_id) -> str | None:
        """Return the page of a topo (a route), built from its id: no request."""
        return TOPO_URL.format(route_id)

    def fetch(self, ctx: FetchContext) -> FetchResult:
        require_secrets(ctx, self.required_secrets)
        headers = {'cle': ctx.secrets['SKITOUR_API_KEY']}
        days = (ctx.now.astimezone(ZoneInfo(TIMEZONE)).date() - ctx.since).days
        days = min(max(days, 1), self.MAX_DAYS)

        result = FetchResult(outings=[], skipped=Counter())
        last_id = _last_id(ctx.cursor)
        for page in range(1, self.rate.max_requests_per_run + 1):
            response = ctx.transport.get(
                API_URL,
                params={'c': 1, 'l': self.PAGE_SIZE, 'j': days, 'p': page},
                headers=headers,
            )
            items = self._items(response)
            for item in items:
                seen = self._handle(item, ctx, result)
                if seen is not None and (last_id is None or seen > last_id):
                    last_id = seen
            if len(items) < self.PAGE_SIZE:
                break
        if self.CRAWL_TOPOS:
            self._crawl_topos(ctx, headers)
        # without any id seen, the previous cursor is kept
        if last_id is not None:
            result.cursor = {'last_id': last_id}
        else:
            result.cursor = dict(ctx.cursor) if ctx.cursor else None
        return result

    def _crawl_topos(self, ctx: FetchContext, headers) -> None:
        """Read the next page of the listing of the topos into the lookup cache.

        One request a run (the API allows 1000 a day), cycling through the pages
        so that every topo is read again every few hundred runs. It never fails
        the run: the outings are read, a topo that is not cached yet only has no
        facts.
        """
        state = ctx.lookups.get('topos:next') or {}
        page = normalise.to_int(state.get('page')) or 1
        try:
            response = ctx.transport.get(TOPOS_URL, params={'p': page}, headers=headers)
            items = self._items(response)
        except (SourceDown, SourceBlocked, ParseError) as e:
            log.info('skitour: topos page %s not read: %s', page, e)
            return
        for item in items:
            slim = slim_topo(item)
            if slim is not None:
                ctx.lookups.put(f'topo:{slim["id"]}', slim)
        ctx.lookups.put(
            'topos:next', {'page': page + 1 if len(items) >= TOPOS_PAGE_SIZE else 1}
        )

    @staticmethod
    def _items(response) -> list:
        if response.status != 200:
            raise ParseError(f'HTTP {response.status} from {response.url}')
        try:
            payload = response.json()
        except ValueError as e:
            raise ParseError(f'not JSON: {e}') from e
        if isinstance(payload, dict) and 'ERROR' in payload:
            message = normalise.clean_text(str(payload['ERROR']), 200) or '?'
            if _REFUSAL.search(message):
                raise SourceBlocked(f'skitour API error: {message}')
            raise ParseError(f'skitour API error: {message}')
        if not isinstance(payload, list):
            raise ParseError(
                f'expected a list of outings, got {type(payload).__name__}'
            )
        return payload

    def _handle(self, item: Any, ctx: FetchContext, result: FetchResult):
        """Add the item to the result; return its id when it has one."""
        item_id = normalise.to_int(item.get('id')) if isinstance(item, dict) else None
        try:
            outing = self._outing(item, item_id, ctx.lookups)
        except (KeyError, TypeError, ValueError) as e:
            log.warning('skitour: skipping outing %r: %s', item_id, e)
            result.item_errors += 1
            return item_id
        if outing.date < ctx.since:
            result.skipped['too_old'] += 1
        else:
            result.outings.append(outing)
        return item_id

    def _outing(self, item: Any, item_id: int | None, lookups=None) -> HarvestedOuting:
        if not isinstance(item, dict):
            raise TypeError('outing is not an object')
        if item_id is None:
            raise KeyError('id')
        title = normalise.clean_text(item.get('titre'), 300)
        if not title:
            raise KeyError('titre')
        if item.get('date') is None:
            raise KeyError('date')
        date = normalise.local_date(item['date'], TIMEZONE)

        author = item.get('auteur')
        massif = item.get('massif')
        summits = [s for s in item.get('sommets') or [] if isinstance(s, dict)]
        altitudes = [
            a for a in (normalise.to_int(s.get('altitude')) for s in summits) if a
        ]
        region = (
            normalise.clean_text(massif.get('nom'), 200) or None
            if isinstance(massif, dict)
            else None
        )

        raw_rating = item.get('dif_ski')
        raw_rating = None if raw_rating is None else str(raw_rating).strip() or None
        rating = normalise.ski_rating(raw_rating)

        lon, lat, quality = self._geometry(summits, item.get('depart'))
        return HarvestedOuting(
            source=self.name,
            external_id=str(item_id),
            url=OUTING_URL.format(item_id),
            title=title,
            date=date,
            activities=('skitouring',),
            author=(
                normalise.clean_text(author.get('pseudo'), 100) or None
                if isinstance(author, dict)
                else None
            ),
            lang='fr',
            region=region,
            country=MASSIF_COUNTRY.get(region) if region else None,
            summit_name=_summit_name(summits),
            ski_rating_min=rating,
            ski_rating_max=rating,
            rating_raw=raw_rating,
            rating_system='c2c_ski' if rating else None,
            steep=normalise.is_steep_ski(rating),
            elevation_max=max(altitudes) if altitudes else None,
            height_diff_up=normalise.to_int(item.get('denivele')),
            orientations=normalise.orientations(item.get('orientation')),
            gpx_url=_gpx_url(item.get('gpx')),
            lon=lon,
            lat=lat,
            geom_quality=quality,
            routes=_routes(item.get('topos'), lookups),
            places=_places(summits, item.get('depart')),
        )

    @staticmethod
    def _geometry(summits, start):
        """Return the highest summit with usable coordinates, else the start point."""
        best = None
        for summit in summits:
            lat, lon = _coordinate(summit.get('lat')), _coordinate(summit.get('lng'))
            if not normalise.valid_lonlat(lon, lat):
                continue
            altitude = normalise.to_int(summit.get('altitude'))
            altitude = altitude if altitude is not None else -1
            if best is None or altitude > best[0]:
                best = (altitude, lon, lat)
        if best is not None:
            return best[1], best[2], 'summit'
        if isinstance(start, dict):
            lat, lon = _coordinate(start.get('lat')), _coordinate(start.get('lng'))
            if normalise.valid_lonlat(lon, lat):
                return lon, lat, 'start'
        return None, None, 'none'


def _coordinate(value) -> float | None:
    """Return a coordinate as float; skitour sends strings ("45.423")."""
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except TypeError, ValueError:
        return None


def _gpx_url(value) -> str | None:
    """Return the absolute link of the GPX file of an outing, if it is a sound one.

    The listing gives a path (`/sorties/gpx/189464.gpx`); an absolute link is
    accepted too. https only, on skitour.fr, a `.gpx` path, at most 500
    characters: anything else is dropped (a link is only ever fetched by the
    tracks phase, which never follows a link to another host).
    """
    if not isinstance(value, str) or not value.strip():
        return None
    url = urljoin(SITE_URL, value.strip())
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme == 'https'
        and (parts.hostname or '').lower() in GPX_HOSTS
        and port in (None, 443)
        and not parts.username
        and parts.path.lower().endswith('.gpx')
        and len(url) <= GPX_URL_MAX_LENGTH
    ):
        return url
    return None


def _summit_name(summits) -> str | None:
    """Return the name of the highest summit (the first one on a tie)."""
    best = None
    for summit in summits:
        name = normalise.clean_text(summit.get('sommet'), 200)
        altitude = normalise.to_int(summit.get('altitude'))
        if name and (best is None or (altitude or -1) > best[0]):
            best = ((altitude if altitude is not None else -1), name)
    return best[1] if best else None


def _places(summits, start) -> tuple[HarvestedPlace, ...]:
    """Return the summits (all of them, in order) and the start of an outing.

    The listing is read every run: an outing without `sommets` (an author can
    remove them) has no places, `()`, never None, so that the job drops the
    links it stored. A summit needs a name (the c2c waypoint is found by it);
    the start only a point (the nearest access waypoint).
    """
    result = []
    for summit in summits:
        name = normalise.clean_text(summit.get('sommet'), 200)
        if not name:
            continue
        lat, lon = _coordinate(summit.get('lat')), _coordinate(summit.get('lng'))
        located = normalise.valid_lonlat(lon, lat)
        result.append(
            HarvestedPlace(
                'summit',
                name=name,
                elevation=normalise.to_int(summit.get('altitude')) or None,
                lon=lon if located else None,
                lat=lat if located else None,
            )
        )
    if isinstance(start, dict):
        lat, lon = _coordinate(start.get('lat')), _coordinate(start.get('lng'))
        if normalise.valid_lonlat(lon, lat):
            result.append(HarvestedPlace('start', lon=lon, lat=lat))
    return tuple(result)


def slim_topo(item) -> dict | None:
    """Return what is kept of a topo of `/api/topos` (its cache entry), or None."""
    if not isinstance(item, dict):
        return None
    topo_id = normalise.to_int(item.get('id'))
    if topo_id is None or topo_id <= 0:
        return None
    start = item.get('depart') if isinstance(item.get('depart'), dict) else {}
    latlon = start.get('latlon') if isinstance(start.get('latlon'), list) else []
    lat = _coordinate(latlon[0]) if len(latlon) == 2 else None
    lon = _coordinate(latlon[1]) if len(latlon) == 2 else None
    located = normalise.valid_lonlat(lon, lat)
    return {
        'id': topo_id,
        'orientation': item.get('orientation') or None,
        'denivele': normalise.to_int(item.get('denivele')),
        'dif_ski': item.get('dif_ski') or None,
        'expo': normalise.to_int(item.get('expo')),
        'difficulte': item.get('difficulte') or None,
        'start': {
            'name': normalise.clean_text(start.get('nom'), 120) or None,
            'elevation': normalise.to_int(start.get('altitude')) or None,
            'lon': lon if located else None,
            'lat': lat if located else None,
        },
    }


def topo_facts(slim) -> dict | None:
    """Return the facts of a cached topo, in c2c's vocabulary (see `normalise`).

    The ski rating, the exposure (`expo` 1 to 4: `E1` to `E4`), the alpine grade
    when it is one of c2c's (`PD-`...; the others, `R`, as written), the
    orientation, the height difference and the start.
    """
    if not isinstance(slim, dict):
        return None
    rating = normalise.ski_rating(slim.get('dif_ski'))
    expo = normalise.to_int(slim.get('expo'))
    grade = slim.get('difficulte')
    grade = grade.strip() if isinstance(grade, str) else None
    ratings = {}
    if expo in (1, 2, 3, 4):
        ratings['ski_exposition'] = f'E{expo}'
    if grade in attributes.global_ratings:
        ratings['global_rating'] = grade
    return normalise.route_facts(
        {
            'height_diff_up': slim.get('denivele'),
            'orientations': slim.get('orientation'),
            'ski_rating_min': rating,
            'ski_rating_max': rating,
            'ratings': ratings,
            'grades_raw': {'difficulte': grade}
            if grade and not ratings.get('global_rating')
            else {},
            'start': slim.get('start'),
        }
    )


def _routes(topos, lookups=None):
    """Return the routes of the topos of an outing, in their order, once each.

    The listing is read every run: no topo means the outing has none (an author
    can remove them), so the result is `()`, never None. A topo already read
    (`topo:<id>` of the lookup cache) gives its route the facts.
    """
    routes = {}
    for topo in topos if isinstance(topos, list) else []:
        if not isinstance(topo, dict):
            continue
        topo_id = normalise.to_int(topo.get('id'))
        if topo_id is None or topo_id <= 0 or topo_id in routes:
            continue
        facts = topo_facts(lookups.get(f'topo:{topo_id}')) if lookups else None
        route = normalise.route(topo_id, topo.get('nom'), facts=facts)
        if route is not None:
            routes[topo_id] = route
    return tuple(routes.values())


def _last_id(cursor) -> int | None:
    value = cursor.get('last_id') if cursor else None
    return normalise.to_int(value)
