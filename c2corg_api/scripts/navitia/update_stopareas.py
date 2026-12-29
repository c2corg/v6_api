"""Refresh the public transport stops near the access waypoints, from Navitia.

For each access waypoint of an area (France by default): the stop areas near it
(places_nearby), the first ones bringing a new line kept
(MAX_STOP_AREA_FOR_1_WAYPOINT at most), and the walking distance to each
(journeys), within MAX_DISTANCE_WAYPOINT_TO_STOPAREA at WALKING_SPEED.

The data (shown by the "Public transport access" box of c2c_ui, and used by
the "reachable by public transport" filter of the routes):
- guidebook.stopareas: a row per line of a stop area (navitia_id, its name,
  "<mode> <code> - <line name>", the network as operator, the position);
- guidebook.waypoints_stopareas: a waypoint linked to each row of a stop area,
  with the walking distance in km (walking duration x WALKING_SPEED);
- guidebook.navitia_map_stops and navitia_map_lines: all the stop areas and
  lines of MAP_COVERAGES, near a waypoint or not. The public transport map
  (transport_tiles/) looks there for the Navitia ids of its stops and lines.

The choice of the stop areas of a waypoint: the nearest first (Navitia sorts
them), MAX_STOP_AREA_FOR_1_WAYPOINT x 3 read; a stop area is kept when it
brings a line (mode and code) the ones kept before do not, so that a waypoint
lists different lines rather than five stops of the same bus. A stop area
whose walk is longer than MAX_DISTANCE_WAYPOINT_TO_STOPAREA / WALKING_SPEED,
or without walking path, is dropped.

The API keeps the stops of a waypoint up to date when the waypoint is saved
(`c2corg_api.process_new_waypoint`); this command follows the changes of the
networks: to run after the yearly timetable change (mid-December) and once the
summer lines are published (early July).

Navitia is paid per call:
- the lines of the stop areas are read by pages of a whole coverage when that
  costs fewer calls than reading them stop area by stop area;
- each stop area is read once.
The calls are counted here, not in the daily budget of the API
(NAVITIA_DAILY_BUDGET): this command uses more than a day of it, on purpose.

Safe for the site: the waypoints are searched first, without holding anything;
then one transaction replaces the stops of the waypoints searched (DELETE, not
TRUNCATE: the readers see the former stops until the commit). A waypoint whose
calls failed keeps its stops; above --max-failures nothing is saved.

    update_navitia_stopareas production.ini --limit 20 --dry-run
    update_navitia_stopareas production.ini
    update_navitia_stopareas production.ini --map-only
    update_navitia_stopareas production.ini --map-only --map-coverages fr-se
"""

import argparse
import itertools
import math
import os
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import NamedTuple

import requests
from sqlalchemy import delete, engine_from_config, insert, text

from c2corg_api.config import get_appsettings, setup_logging
from c2corg_api.models.stoparea import NavitiaMapLine, NavitiaMapStop
from c2corg_api.views.navitia import BASE_URL

FRANCE_AREA_ID = 14274
# the coverages of the regions of the public transport map
# (transport_tiles/regions.json): always read whole
MAP_COVERAGES = ('fr-se', 'fr-sw', 'ch')
TIMEOUT = 30
# the size of the pages of stop areas, as tried on 2026-12-21
PAGE_SIZE = 200
# reading the stop areas one by one costs about this many calls per waypoint
# (an estimate): a coverage is read whole when its pages cost fewer calls
CALLS_PER_WAYPOINT = 2
PROGRESS_EVERY = 100
# a temporary failure of Navitia (429, 5xx, network): tried again this many
# times, after RETRY_DELAY seconds doubled each time (or Retry-After)
RETRIES = 3
RETRY_DELAY = 5
MAX_RETRY_DELAY = 60
SAVE_BATCH = 5000  # rows per statement


@dataclass(frozen=True)
class Params:
    """The search parameters, from the environment of the API."""

    max_distance: int  # metres
    walking_speed: float  # metres per second
    max_stops: int

    @property
    def max_duration(self):
        """The longest walk, in seconds."""
        return int(self.max_distance / self.walking_speed)

    @classmethod
    def from_env(cls):
        return cls(
            max_distance=int(os.environ['MAX_DISTANCE_WAYPOINT_TO_STOPAREA']),
            walking_speed=float(os.environ['WALKING_SPEED']),
            max_stops=int(os.environ['MAX_STOP_AREA_FOR_1_WAYPOINT']),
        )


class Line(NamedTuple):
    mode: str
    code: str
    name: str
    network: str

    @property
    def label(self):
        """The `line` column of guidebook.stopareas."""
        return f'{self.mode} {self.code} - {self.name}'


class Stop(NamedTuple):
    navitia_id: str
    name: str
    lon: float
    lat: float
    lines: tuple
    distance_km: float


class Waypoint(NamedTuple):
    document_id: int
    lon: float
    lat: float
    coverage: str | None


class NavitiaError(Exception):
    """A call refused or failed (quota, server, network)."""


class Navitia:
    """The calls to Navitia, counted by kind; a session per thread."""

    def __init__(self, api_key):
        self._headers = {'Authorization': api_key}
        self._local = threading.local()
        self._lock = threading.Lock()
        self.calls = Counter()

    def get(self, kind, path, params=None):
        """Return the answer, or None when Navitia answers 404 (nothing found).

        A temporary failure (429, 5xx, network) is tried again RETRIES times,
        after Retry-After or a growing delay: a short burst of errors must not
        lose a run already paid for.
        """
        session = getattr(self._local, 'session', None)
        if session is None:
            session = self._local.session = requests.Session()
        for attempt in range(RETRIES + 1):
            with self._lock:
                self.calls[kind] += 1
            retry_after = None
            try:
                response = session.get(
                    f'{BASE_URL}{path}',
                    headers=self._headers,
                    params=params,
                    timeout=TIMEOUT,
                )
            except requests.RequestException as e:
                error = NavitiaError(f'{kind}: {e}')
            else:
                if response.status_code == 404:
                    return None
                if response.status_code == 200:
                    return response.json()
                error = NavitiaError(f'{kind}: HTTP {response.status_code}')
                if response.status_code != 429 and response.status_code < 500:
                    raise error
                retry_after = response.headers.get('Retry-After')
            if attempt == RETRIES:
                raise error
            time.sleep(retry_delay(attempt, retry_after))
        raise AssertionError('unreachable')


def retry_delay(attempt, retry_after=None):
    """Return the seconds to wait before trying a call again."""
    if retry_after and retry_after.isdigit():
        return min(int(retry_after), MAX_RETRY_DELAY)
    return min(RETRY_DELAY * 2**attempt, MAX_RETRY_DELAY)


def lines_of(stop_area):
    """Return the lines of a stop area of Navitia."""
    return tuple(
        Line(
            mode=(line.get('commercial_mode') or {}).get('name', ''),
            code=line.get('code', ''),
            name=line.get('name', ''),
            network=(line.get('network') or {}).get('name', ''),
        )
        for line in stop_area.get('lines') or []
    )


class MapStop(NamedTuple):
    navitia_id: str
    name: str
    region: str
    lon: float
    lat: float
    line_ids: tuple


class MapLine(NamedTuple):
    navitia_id: str
    code: str
    name: str
    network: str
    mode: str
    region: str


class MapNetwork:
    """The stop areas and lines of the coverages of the map, by Navitia id."""

    def __init__(self):
        self.stops = {}
        self.lines = {}

    def add(self, region, stop_areas):
        for area in stop_areas:
            line_ids = []
            for line, labels in zip(
                area.get('lines') or [], lines_of(area), strict=True
            ):
                if line_id := line.get('id'):
                    line_ids.append(line_id)
                    self.lines.setdefault(
                        line_id,
                        MapLine(
                            navitia_id=line_id,
                            code=labels.code or '',
                            name=labels.name or '',
                            network=labels.network or '',
                            mode=labels.mode or '',
                            region=region,
                        ),
                    )
            coord = area.get('coord') or {}
            lon, lat = float(coord.get('lon') or 0), float(coord.get('lat') or 0)
            if not lon and not lat:
                # Navitia gives 0;0 to a stop area without position
                continue
            known = self.stops.get(area['id'])
            if known:
                # a stop area of several coverages (a station)
                line_ids = [*known.line_ids, *line_ids]
                region = known.region
            self.stops[area['id']] = MapStop(
                navitia_id=area['id'],
                name=area.get('name') or '',
                region=region,
                lon=lon,
                lat=lat,
                line_ids=tuple(dict.fromkeys(line_ids)),
            )


class LineCatalog:
    """The lines of the stop areas, each stop area read once.

    Whole coverages are read by pages of stop areas (depth 3 gives their
    lines); a stop area missing from them (a coverage not read, a border) is
    read alone.
    """

    def __init__(self, navitia, page_size=PAGE_SIZE):
        self._navitia = navitia
        self._page_size = page_size
        self._lines = {}
        self._loaded = set()
        # stop area id: Future of the read in progress
        self._reading = {}
        self._lock = threading.Lock()

    def load_coverage(self, coverage, max_pages, network=None):
        """Read the stop areas of a coverage, unless it takes over max_pages calls.

        They are added to the network (MapNetwork) when one is given.
        """
        if coverage in self._loaded:
            return True
        first = self._read_page(coverage, 0, network)
        total = first['pagination']['total_result']
        pages = math.ceil(total / self._page_size)
        if pages > max_pages:
            print(
                f'{coverage}: {total} stop areas, {pages} pages: read one by one',
                flush=True,
            )
            return False
        for page in range(1, pages):
            self._read_page(coverage, page, network)
        self._loaded.add(coverage)
        print(f'{coverage}: {total} stop areas read in {pages} pages', flush=True)
        return True

    def _read_page(self, coverage, page, network=None):
        data = self._navitia.get(
            'stop_areas',
            f'/coverage/{coverage}/stop_areas',
            {
                'count': self._page_size,
                'start_page': page,
                'depth': 3,
                'disable_geojson': 'true',
            },
        )
        if data is None:
            raise NavitiaError(f'stop_areas: coverage {coverage} not found')
        stop_areas = data.get('stop_areas', [])
        if network is not None:
            network.add(coverage, stop_areas)
        found = {area['id']: lines_of(area) for area in stop_areas}
        with self._lock:
            for stop_id, lines in found.items():
                # a stop area in several coverages (a station): the lines of all
                known = self._lines.get(stop_id, ())
                self._lines[stop_id] = known + tuple(
                    line for line in lines if line not in known
                )
        return data

    def lines(self, stop_id):
        """Return the lines of a stop area; read once, even by several threads."""
        with self._lock:
            if stop_id in self._lines:
                return self._lines[stop_id]
            # a thread reading it already: wait for its answer
            reading = self._reading.get(stop_id)
            if reading is None:
                reading = self._reading[stop_id] = Future()
                owner = True
            else:
                owner = False
        if not owner:
            return reading.result()
        try:
            data = self._navitia.get('places', f'/places/{stop_id}')
            places = (data or {}).get('places') or []
            found = lines_of(places[0].get('stop_area') or {}) if places else ()
        except BaseException as e:
            # the waiting threads fail with it; read again by a later waypoint
            with self._lock:
                del self._reading[stop_id]
            reading.set_exception(e)
            raise
        with self._lock:
            self._lines[stop_id] = found
            del self._reading[stop_id]
        reading.set_result(found)
        return found


def walking_duration(navitia, params, stop_id, lon, lat):
    """Return the walk from a stop area to a point, in seconds, or None."""
    data = navitia.get(
        'journeys',
        '/journeys',
        {
            'from': stop_id,
            'to': f'{lon};{lat}',
            'walking_speed': params.walking_speed,
            'max_walking_direct_path_duration': params.max_duration,
            'direct_path_mode[]': 'walking',
            'direct_path': 'only_with_alternatives',
        },
    )
    if not data or 'error' in data or not data.get('journeys'):
        return None
    return data['journeys'][0].get('duration')


def search_waypoint(navitia, catalog, params, waypoint):
    """Return the stops of a waypoint; raise NavitiaError when a call failed."""
    data = navitia.get(
        'places_nearby',
        f'/coord/{waypoint.lon};{waypoint.lat}/places_nearby',
        {
            'type[]': 'stop_area',
            # more stop areas than kept, to choose from
            'count': params.max_stops * 3,
            'distance': params.max_distance,
            'disable_geojson': 'true',
        },
    )
    places = [
        place
        for place in (data or {}).get('places_nearby') or []
        if place.get('embedded_type') == 'stop_area'
    ]

    # nearest first (Navitia sorts them): a stop area is kept when it brings
    # a line the ones kept before do not
    selected = []
    known = set()
    for place in places:
        if len(selected) >= params.max_stops:
            break
        lines = catalog.lines(place['id'])
        transports = {(line.mode, line.code) for line in lines}
        if transports - known:
            known |= transports
            selected.append((place, lines))

    stops = []
    for place, lines in selected:
        duration = walking_duration(
            navitia, params, place['id'], waypoint.lon, waypoint.lat
        )
        if duration is None or duration > params.max_duration:
            continue
        coord = place['stop_area']['coord']
        stops.append(
            Stop(
                navitia_id=place['id'],
                name=place['name'],
                lon=float(coord['lon']),
                lat=float(coord['lat']),
                lines=lines,
                distance_km=round(duration * params.walking_speed / 1000, 2),
            )
        )
    return stops


def read_waypoints(connection, area_id, limit=None):
    """Return the access waypoints of an area, with their Navitia coverage."""
    rows = connection.execute(
        text(
            """
            SELECT w.document_id,
                   ST_X(p.point) AS lon,
                   ST_Y(p.point) AS lat,
                   c.coverage_type::text AS coverage
            FROM guidebook.waypoints w
            JOIN guidebook.documents d ON d.document_id = w.document_id
            JOIN guidebook.documents_geometries g
              ON g.document_id = w.document_id
            JOIN guidebook.area_associations aa
              ON aa.document_id = w.document_id AND aa.area_id = :area_id
            CROSS JOIN LATERAL (SELECT ST_Transform(g.geom, 4326) AS point) p
            LEFT JOIN LATERAL (
                SELECT coverage_type FROM guidebook.navitia_coverages nc
                WHERE ST_Contains(nc.geom, p.point)
                ORDER BY coverage_type LIMIT 1
            ) c ON true
            WHERE w.waypoint_type = 'access'
              AND d.redirects_to IS NULL
              AND g.geom IS NOT NULL
            ORDER BY w.document_id
            LIMIT :limit
            """
        ),
        {'area_id': area_id, 'limit': limit},
    )
    return [Waypoint(*row) for row in rows]


def load_catalogs(catalog, waypoints, mode):
    """Read the whole coverages worth it (mode auto), all of them or none."""
    if mode == 'never':
        return
    per_coverage = Counter(w.coverage for w in waypoints if w.coverage)
    for coverage, count in sorted(per_coverage.items()):
        max_pages = math.inf if mode == 'always' else count * CALLS_PER_WAYPOINT
        catalog.load_coverage(coverage, max_pages)


def load_map(catalog, coverages=MAP_COVERAGES):
    """Read the coverages of the map whole: their stop areas and lines."""
    network = MapNetwork()
    for coverage in coverages:
        catalog.load_coverage(coverage, math.inf, network)
    return network


def search_all(navitia, catalog, params, waypoints, workers, max_failures):
    """Return the stops of the waypoints, {id: [Stop]}, and the ids failed.

    Stops early once the failures are over max_failures (a share of the
    waypoints): the run cannot be saved anyway, the calls left are spared.
    """
    results = {}
    failed = []
    allowed = max_failures * len(waypoints)
    lock = threading.Lock()
    # checked before the calls of each waypoint: the waypoints already queued
    # make none once the run cannot be saved
    stop = threading.Event()

    def search(waypoint):
        if stop.is_set():
            return
        try:
            stops = search_waypoint(navitia, catalog, params, waypoint)
        # an answer of an unexpected shape, or any error, fails its waypoint
        # only, counted: never a waypoint neither searched nor failed
        except Exception as e:
            with lock:
                failed.append(waypoint.document_id)
                print(f'waypoint {waypoint.document_id}: {e}', flush=True)
                if len(failed) > allowed and not stop.is_set():
                    print('Too many failures: stopping', flush=True)
                    stop.set()
            return
        with lock:
            results[waypoint.document_id] = stops

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(search, w) for w in waypoints]
        try:
            for done, _ in enumerate(as_completed(futures), start=1):
                if done % PROGRESS_EVERY == 0:
                    print(
                        f'{done}/{len(waypoints)} waypoints, '
                        f'{sum(navitia.calls.values())} Navitia calls, '
                        f'{len(failed)} failed',
                        flush=True,
                    )
        except KeyboardInterrupt:
            # interrupted: the waypoints queued make no call (paid)
            stop.set()
            executor.shutdown(cancel_futures=True)
            raise
    return results, failed


def save(connection, results):
    """Replace the stops of the waypoints searched, {waypoint id: [Stop]}.

    The stop areas found are written again with their current lines (a row
    per line, as the API does); the other waypoints linked to them are linked
    to the new rows. The rows no waypoint uses any more are deleted.
    """
    waypoint_ids = list(results)
    stops = {stop.navitia_id: stop for found in results.values() for stop in found}
    stop_ids = list(stops)

    # the waypoints saved meanwhile (process_new_waypoint) wait for the commit
    # (a few seconds) instead of writing links this transaction would lose; the
    # readers are not blocked
    connection.execute(
        text(
            'LOCK TABLE guidebook.waypoints_stopareas, guidebook.stopareas '
            'IN SHARE ROW EXCLUSIVE MODE'
        )
    )

    # the links of the waypoints no more access waypoints (another type,
    # merged, no position): the TRUNCATE of the former bash script removed them
    stale = connection.execute(
        text(
            """
            DELETE FROM guidebook.waypoints_stopareas ws
            WHERE NOT EXISTS (
                SELECT 1 FROM guidebook.waypoints w
                JOIN guidebook.documents d ON d.document_id = w.document_id
                JOIN guidebook.documents_geometries g
                  ON g.document_id = w.document_id
                WHERE w.document_id = ws.waypoint_id
                  AND w.waypoint_type = 'access'
                  AND d.redirects_to IS NULL
                  AND g.geom IS NOT NULL)
            """
        )
    ).rowcount

    # the other waypoints (failed, outside the area) linked to these stop areas
    kept = connection.execute(
        text(
            """
            SELECT DISTINCT ON (ws.waypoint_id, s.navitia_id)
                   ws.waypoint_id, s.navitia_id, ws.distance
            FROM guidebook.waypoints_stopareas ws
            JOIN guidebook.stopareas s ON s.stoparea_id = ws.stoparea_id
            WHERE s.navitia_id = ANY(:stop_ids)
              AND ws.waypoint_id <> ALL(:waypoint_ids)
            """
        ),
        {'stop_ids': stop_ids, 'waypoint_ids': waypoint_ids},
    ).all()

    connection.execute(
        text(
            """
            DELETE FROM guidebook.waypoints_stopareas
            WHERE waypoint_id = ANY(:waypoint_ids)
               OR stoparea_id IN (
                   SELECT stoparea_id FROM guidebook.stopareas
                   WHERE navitia_id = ANY(:stop_ids))
            """
        ),
        {'stop_ids': stop_ids, 'waypoint_ids': waypoint_ids},
    )
    connection.execute(
        text('DELETE FROM guidebook.stopareas WHERE navitia_id = ANY(:stop_ids)'),
        {'stop_ids': stop_ids},
    )

    rows = [(stop, line) for stop in stops.values() for line in stop.lines]
    row_ids = defaultdict(list)
    if rows:
        new_ids = connection.execute(
            text(
                """
                SELECT nextval(pg_get_serial_sequence(
                    'guidebook.stopareas', 'stoparea_id'))
                FROM generate_series(1, :count)
                """
            ),
            {'count': len(rows)},
        ).scalars()
        new_ids = list(new_ids)
        for row_id, (stop, _) in zip(new_ids, rows, strict=True):
            row_ids[stop.navitia_id].append(row_id)
        # one statement for all the rows (arrays): the lock is held seconds,
        # not a round trip per row
        connection.execute(
            text(
                """
                INSERT INTO guidebook.stopareas
                    (stoparea_id, navitia_id, stoparea_name, line, operator, geom)
                SELECT id, navitia_id, name, line, operator,
                       ST_Transform(ST_SetSRID(ST_MakePoint(lon, lat), 4326), 3857)
                FROM unnest(
                    CAST(:ids AS integer[]), CAST(:navitia_ids AS text[]),
                    CAST(:names AS text[]), CAST(:lines AS text[]),
                    CAST(:operators AS text[]), CAST(:lons AS float8[]),
                    CAST(:lats AS float8[]))
                    AS t(id, navitia_id, name, line, operator, lon, lat)
                """
            ),
            {
                'ids': new_ids,
                'navitia_ids': [stop.navitia_id for stop, _ in rows],
                'names': [stop.name for stop, _ in rows],
                'lines': [line.label for _, line in rows],
                'operators': [line.network for _, line in rows],
                'lons': [stop.lon for stop, _ in rows],
                'lats': [stop.lat for stop, _ in rows],
            },
        )

    links = [
        (waypoint_id, stop.navitia_id, stop.distance_km)
        for waypoint_id, found in results.items()
        for stop in found
    ] + [tuple(row) for row in kept]
    link_values = [
        (row_id, waypoint_id, distance)
        for waypoint_id, navitia_id, distance in links
        for row_id in row_ids[navitia_id]
    ]
    if link_values:
        connection.execute(
            text(
                """
                INSERT INTO guidebook.waypoints_stopareas
                    (stoparea_id, waypoint_id, distance)
                SELECT * FROM unnest(
                    CAST(:stoparea_ids AS integer[]),
                    CAST(:waypoint_ids AS integer[]),
                    CAST(:distances AS float8[]))
                """
            ),
            {
                'stoparea_ids': [link[0] for link in link_values],
                'waypoint_ids': [link[1] for link in link_values],
                'distances': [link[2] for link in link_values],
            },
        )

    orphans = connection.execute(
        text(
            """
            DELETE FROM guidebook.stopareas s
            WHERE NOT EXISTS (
                SELECT 1 FROM guidebook.waypoints_stopareas ws
                WHERE ws.stoparea_id = s.stoparea_id)
            """
        )
    ).rowcount
    return {
        'waypoints': len(waypoint_ids),
        'stop areas': len(stops),
        'lines': len(rows),
        'links': len(link_values),
        'unused rows deleted': orphans,
        'links of former access waypoints deleted': stale,
    }


def save_map(connection, network):
    """Replace the stop areas and lines of the map."""
    # an answer without any stop or line is a failure: keep the former ones
    if not network.stops or not network.lines:
        raise NavitiaError('no stop area or line for the map')
    for table, rows in (
        (NavitiaMapStop, network.stops.values()),
        (NavitiaMapLine, network.lines.values()),
    ):
        connection.execute(delete(table))
        for batch in itertools.batched(rows, SAVE_BATCH, strict=False):
            connection.execute(insert(table), [row._asdict() for row in batch])
    return {'map stops': len(network.stops), 'map lines': len(network.lines)}


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description='Refresh the public transport stops near the access '
        'waypoints, from Navitia (NAVITIA_API_KEY, '
        'MAX_DISTANCE_WAYPOINT_TO_STOPAREA, WALKING_SPEED and '
        'MAX_STOP_AREA_FOR_1_WAYPOINT in the environment).'
    )
    parser.add_argument('config_uri', help='the settings, e.g. production.ini')
    parser.add_argument(
        '--area',
        type=int,
        default=FRANCE_AREA_ID,
        help=f'the area of the waypoints (default: France, {FRANCE_AREA_ID})',
    )
    parser.add_argument(
        '--limit', type=int, help='only the first waypoints, to try the command'
    )
    parser.add_argument(
        '--workers', type=int, default=4, help='waypoints searched at once'
    )
    parser.add_argument(
        '--catalog',
        choices=['auto', 'always', 'never'],
        default='auto',
        help='read the stop areas of whole coverages: when it costs fewer '
        'calls (auto), always or never',
    )
    parser.add_argument(
        '--page-size', type=int, default=PAGE_SIZE, help='stop areas per page'
    )
    parser.add_argument(
        '--max-failures',
        type=float,
        default=0.05,
        help='share of the waypoints whose calls may fail; above, nothing '
        'is saved (default: 0.05)',
    )
    parser.add_argument(
        '--dry-run', action='store_true', help='search the stops, save nothing'
    )
    parser.add_argument(
        '--map-only',
        action='store_true',
        help='only the stop areas and lines of the public transport map '
        f'({", ".join(MAP_COVERAGES)}): the stops of the waypoints are left as '
        'they are',
    )
    parser.add_argument(
        '--map-coverages',
        nargs='+',
        choices=MAP_COVERAGES,
        default=MAP_COVERAGES,
        metavar='COVERAGE',
        help='only these coverages of the map, for a trial: the map then has '
        'no timetable elsewhere',
    )
    return parser.parse_args(argv[1:])


def save_and_report(engine, dry_run, *saves):
    """Save in one transaction, unless dry_run; print what was saved."""
    if dry_run:
        print('Dry run: nothing saved')
        return 0
    summary = {}
    with engine.begin() as connection:
        for function, data in saves:
            summary |= function(connection, data)
    print('Saved: ' + ', '.join(f'{n} {what}' for what, n in summary.items()))
    return 0


def main(argv=sys.argv):
    args = parse_args(argv)
    setup_logging(args.config_uri)
    api_key = os.getenv('NAVITIA_API_KEY')
    if not api_key:
        sys.exit('NAVITIA_API_KEY is not set')
    try:
        params = Params.from_env()
    except (KeyError, ValueError) as e:
        sys.exit(f'missing or invalid search parameter: {e}')

    settings = get_appsettings(args.config_uri)
    engine = engine_from_config(settings, 'sqlalchemy.')
    navitia = Navitia(api_key)
    catalog = LineCatalog(navitia, args.page_size)
    network = None
    # a trial (--limit) or a part of France must not read whole coverages
    whole = args.area == FRANCE_AREA_ID and not args.limit
    if args.map_only or (whole and args.catalog != 'never'):
        try:
            network = load_map(catalog, args.map_coverages)
        except NavitiaError as e:
            sys.exit(f'reading the stop areas failed, nothing saved: {e}')
        print(
            f'map: {len(network.stops)} stop areas, {len(network.lines)} lines',
            flush=True,
        )
    if args.map_only:
        print(f'Navitia calls: {sum(navitia.calls.values())}')
        return save_and_report(engine, args.dry_run, (save_map, network))

    # no transaction held during the search
    with engine.connect() as connection:
        waypoints = read_waypoints(connection, args.area, args.limit)
    print(f'{len(waypoints)} access waypoints', flush=True)

    try:
        load_catalogs(catalog, waypoints, args.catalog)
    except NavitiaError as e:
        sys.exit(f'reading the stop areas failed, nothing saved: {e}')
    results, failed = search_all(
        navitia, catalog, params, waypoints, args.workers, args.max_failures
    )
    calls = ', '.join(f'{kind} {n}' for kind, n in sorted(navitia.calls.items()))
    print(f'Navitia calls: {sum(navitia.calls.values())} ({calls})')
    print(f'{len(results)} waypoints searched, {len(failed)} failed')

    if len(failed) > args.max_failures * len(waypoints):
        print('Too many failures: nothing saved')
        return 1
    saves = [(save, results)]
    if network:
        saves.append((save_map, network))
    return save_and_report(engine, args.dry_run, *saves)


if __name__ == '__main__':
    sys.exit(main())
