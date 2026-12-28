"""Gives the lines and stops of OpenStreetMap their Navitia id.

The map asks Navitia (paid per call) for the timetable of a line or a stop by
its id: found here once for all the clicks. Reads the result of the osm step
and the stop areas and lines imported from Navitia
(`update_navitia_stopareas`: guidebook.navitia_map_stops, navitia_map_lines).

They have no id in common: those of Navitia come from the operators, and few
lines and stops of OpenStreetMap carry one. A wrong timetable is worse than none,
so when in doubt there is no id, and the map tells the timetable is unknown.

* a stop gets the ``navitia_id`` of the stop area of the same
  name within SAME_NAME_DISTANCE meters, or whose name has all its words (or the
  reverse) within SIMILAR_NAME_DISTANCE meters;
* a line gets the one of the Navitia line that has its number and a mode of the
  same kind, and serves its stops: MIN_SHARE of them when the networks have a
  word in common, MIN_SHARE_OTHER_NETWORK otherwise. Two lines that fit as well:
  none is chosen;
* a stop area near an access waypoint (guidebook.stopareas) that no stop of
  OpenStreetMap was matched with is added as a stop of its own (``source=navitia``).

A line or a stop that Navitia does not have stays on the map, without id.

    DATABASE_URL=postgresql://... python3 match.py osm_dir matched_dir [--dry-run]

The share of the lines and stops matched is printed, and kept in report.json:
when it falls by more than MAX_DROP points since the last run, nothing is
written (FORCE=1 to accept it).
"""

import json
import math
import os
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from typing import NamedTuple

import shapely
from reconcile import read, write
from shapely.geometry import box, shape

SAME_NAME_DISTANCE = 150
SIMILAR_NAME_DISTANCE = 50
# a line serves a stop area this close to one of its stops, or to its drawing
LINE_DISTANCE = 150
DRAWING_DISTANCE = 50
# share of the stops of a line that the Navitia line must serve (without stops
# in OpenStreetMap: share of the Navitia stops along the drawing)
MIN_SHARE = 0.5
MIN_SHARE_OTHER_NETWORK = 0.8
MAX_DROP = 10
STOP_MIN_ZOOM = 12
METERS_PER_DEGREE = 111_320

# the words of a network name that say nothing of which network it is
COMMON_WORDS = set(
    'agglo agglomeration autocars bus car cars commun communaute communes compagnie '
    'des departement departemental en express interurbain interurbains les ligne '
    'lignes linee mobilite mobilites navette navettes pays public region regional '
    'regionale regionaux regie reseau reseaux scolaire scolaires service services '
    'societe the trans transport transports transporti trasporti tram urbain urbaine '
    'urbains verkehrsbetriebe ville'.split()
)
# the kinds of vehicles in the names of the Navitia modes ("Autocar", "TER"),
# the first that has a word of the name wins: a cable car is no car
MODE_KINDS = (
    ('cable', 'cable telepherique telecabine telesiege gondola seilbahn funivia'),
    ('funicular', 'funicular funiculaire standseilbahn funicolare'),
    ('water', 'ferry boat bateau maritime fluviale fluvial schiff ship battello'),
    ('road', 'bus car coach autocar trolleybus trolley navette shuttle taxi tad bhns'),
    ('urban', 'tram tramway metro subway underground monorail'),
    (
        'rail',
        'train rail railway ter tgv rer sncf intercites intercity eurocity ice '
        'ouigo transilien transn regionalzug regio regioexpress interregio bahn '
        'zug treno express crossrail',
    ),
)
# the kinds that a mode of OpenStreetMap may have in Navitia
KINDS_OF_MODE = {
    'bus': {'road'},
    'trolleybus': {'road'},
    'tram': {'urban', 'rail'},
    'light_rail': {'urban', 'rail'},
    'subway': {'urban'},
    'monorail': {'urban', 'cable', 'funicular'},
    'train': {'rail'},
    'funicular': {'funicular', 'cable', 'rail', 'urban'},
    'aerialway': {'cable'},
    'ferry': {'water'},
}

STOPS_QUERY = """
    SELECT navitia_id, name, lon, lat, line_ids
    FROM guidebook.navitia_map_stops
"""
LINES_QUERY = """
    SELECT navitia_id, code, name, network, mode
    FROM guidebook.navitia_map_lines
"""
# a row per line of a stop area: one stop on the map
ACCESS_QUERY = """
    SELECT navitia_id, min(stoparea_name) AS name, min(operator) AS operator,
           array_agg(DISTINCT line) AS labels,
           min(ST_X(ST_Transform(geom, 4326))) AS lon,
           min(ST_Y(ST_Transform(geom, 4326))) AS lat
    FROM guidebook.stopareas
    WHERE geom IS NOT NULL
    GROUP BY navitia_id
"""


class Stop(NamedTuple):
    navitia_id: str
    name: str
    lon: float
    lat: float
    line_ids: tuple


class Line(NamedTuple):
    navitia_id: str
    code: str
    name: str
    network: str
    mode: str


class AccessStop(NamedTuple):
    navitia_id: str
    name: str
    operator: str
    labels: tuple
    lon: float
    lat: float


def letters(text):
    decomposed = unicodedata.normalize('NFKD', text or '')
    return ''.join(c for c in decomposed if not unicodedata.combining(c)).lower()


def normalize(text):
    """Lower case letters and digits only: to compare names written differently."""
    return re.sub(r'[^a-z0-9]+', '', letters(text))


def number_keys(number):
    """Return the ways of writing the number of a line: "TER 41" is also "41"."""
    short = re.sub(r'^(ligne|line|linie|ter|bus|tram|car)\b', '', letters(number))
    return {normalize(number), normalize(short)} - {''}


def words(text):
    return set(re.findall(r'[a-z0-9]{3,}', letters(text)))


def similar_names(left, right):
    """Tell whether all the words of a name are in the other."""
    left, right = words(left), words(right)
    return bool(left and right) and (left <= right or right <= left)


def mode_kind(mode):
    """Return the kind of vehicle of a Navitia mode, None when it is not known."""
    found = set(re.findall(r'[a-z0-9]+', letters(mode)))
    for kind, names in MODE_KINDS:
        if found & set(names.split()):
            return kind
    return None


def compatible_modes(osm_mode, navitia_mode):
    kind = mode_kind(navitia_mode)
    # a mode never seen: the number, the stops and the network decide
    return kind is None or kind in KINDS_OF_MODE.get(osm_mode, {kind})


def distance(lon1, lat1, lon2, lat2):
    """Distance in meters, accurate enough below a few hundred meters."""
    dx = (lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
    dy = lat2 - lat1
    return math.hypot(dx, dy) * METERS_PER_DEGREE


class Navitia:
    """The stop areas and lines of Navitia, found by place and by number."""

    def __init__(self, stops, lines):
        self.stops = stops
        self.lines = {line.navitia_id: line for line in lines}
        self.tree = shapely.STRtree(
            shapely.points([s.lon for s in stops], [s.lat for s in stops])
        )
        self.by_number = defaultdict(set)
        for line in lines:
            for key in number_keys(line.code):
                self.by_number[key].add(line.navitia_id)
        # the lines without a code are known by their name ("Léman Express")
        for line in lines:
            if not line.code and normalize(line.name):
                self.by_number[normalize(line.name)].add(line.navitia_id)
        self.stop_count = Counter(i for stop in stops for i in stop.line_ids)

    def around(self, lon, lat, max_distance):
        """Return the stop areas within max_distance meters, as (distance, stop)."""
        d_lat = max_distance / METERS_PER_DEGREE
        d_lon = d_lat / max(math.cos(math.radians(lat)), 0.01)
        found = self.tree.query(box(lon - d_lon, lat - d_lat, lon + d_lon, lat + d_lat))
        near = [
            (distance(lon, lat, self.stops[i].lon, self.stops[i].lat), self.stops[i])
            for i in found
        ]
        return sorted((n for n in near if n[0] <= max_distance), key=lambda n: n[:1])

    def along(self, geometry):
        """Return the stop areas along a drawing."""
        # degrees: a little further to the north and south than to the east
        reach = DRAWING_DISTANCE / METERS_PER_DEGREE * 1.4
        found = self.tree.query(geometry, predicate='dwithin', distance=reach)
        return [self.stops[i] for i in found]

    def named(self, lon, lat, name):
        """Return the stop areas around with that name, the most alike first."""
        near = self.around(lon, lat, SAME_NAME_DISTANCE)
        same = [s for _, s in near if normalize(s.name) == normalize(name) != '']
        similar = [
            stop
            for meters, stop in near
            if meters <= SIMILAR_NAME_DISTANCE
            and stop not in same
            and similar_names(stop.name, name)
        ]
        return same + similar

    def served(self, feature, candidates):
        """Return the share of the stops of a line that each candidate serves.

        As {line id: (share, number of stops)}, the share out of the stops of the
        line, or out of those of the candidate when OpenStreetMap has none.
        """
        positions = feature['properties'].get('stops') or []
        votes = Counter()
        for lon, lat in positions:
            votes.update(
                candidates.intersection(
                    line_id
                    for _, stop in self.around(lon, lat, LINE_DISTANCE)
                    for line_id in stop.line_ids
                )
            )
        if not positions:
            for stop in self.along(shape(feature['geometry'])):
                votes.update(candidates.intersection(stop.line_ids))
        return {
            line_id: (count / (len(positions) or self.stop_count[line_id]), count)
            for line_id, count in votes.items()
        }

    def find_line(self, feature):
        properties = feature['properties']
        keys = number_keys(properties.get('ref')) or {normalize(properties.get('name'))}
        candidates = {
            line_id
            for key in keys
            for line_id in self.by_number.get(key, ())
            if compatible_modes(properties['mode'], self.lines[line_id].mode)
        }
        if not candidates:
            return None

        network = words(properties.get('network')) | words(properties.get('operator'))
        network -= COMMON_WORDS
        # one stop in common is not enough, unless the line has a single one
        single = len(properties.get('stops') or []) == 1
        accepted = []
        for line_id, (share, count) in self.served(feature, candidates).items():
            common = len(network & words(self.lines[line_id].network))
            needed = MIN_SHARE if common else MIN_SHARE_OTHER_NETWORK
            if share >= needed and (count >= 2 or (single and common)):
                accepted.append(((common > 0, count, common), line_id))
        accepted.sort(reverse=True)
        if not accepted or (len(accepted) > 1 and accepted[0][0] == accepted[1][0]):
            return None
        return self.lines[accepted[0][1]]


def match_lines(features, navitia, counts):
    for feature in features:
        line = navitia.find_line(feature)
        properties = feature['properties']
        # only there for the matching: not in the tiles
        properties.pop('stops', None)
        counts['lines'] += 1
        counts[f'lines:{properties["mode"]}'] += 1
        if line:
            counts['lines matched'] += 1
            counts[f'lines matched:{properties["mode"]}'] += 1
            properties['navitia_id'] = line.navitia_id
        yield feature


def access_feature(access, stop, lines):
    codes = {lines[i].code for i in stop.line_ids if i in lines} - {''}
    properties = {
        'name': access.name,
        'lines': ','.join(sorted(codes or access.labels)),
        'navitia_id': access.navitia_id,
        'operator': access.operator,
        'source': 'navitia',
        'tippecanoe': {'minzoom': STOP_MIN_ZOOM},
    }
    return {
        'type': 'Feature',
        'properties': {key: value for key, value in properties.items() if value},
        'geometry': {'type': 'Point', 'coordinates': [access.lon, access.lat]},
    }


def match_stops(features, navitia, access_stops, counts):
    """Yield the stops, then the stop areas of access waypoints not among them."""
    on_the_map = set()
    for feature in features:
        lon, lat = feature['geometry']['coordinates']
        found = navitia.named(lon, lat, feature['properties'].get('name'))
        on_the_map.update(stop.navitia_id for stop in found)
        counts['stops'] += 1
        if found:
            counts['stops matched'] += 1
            feature['properties']['navitia_id'] = found[0].navitia_id
        yield feature
    by_id = {stop.navitia_id: stop for stop in navitia.stops}
    for access in access_stops:
        if access.navitia_id not in on_the_map:
            counts['stops added'] += 1
            yield access_feature(access, by_id[access.navitia_id], navitia.lines)


def rates(counts):
    return {
        kind: round(100 * counts[f'{kind} matched'] / counts[kind], 1)
        for kind in ('lines', 'stops')
        if counts[kind]
    }


def report(counts):
    for kind, rate in rates(counts).items():
        print(
            f'{kind}: {counts[f"{kind} matched"]} of {counts[kind]} matched, {rate} %'
        )
    for key in sorted(k for k in counts if k.startswith('lines:')):
        mode = key.removeprefix('lines:')
        print(f'  {mode}: {counts[f"lines matched:{mode}"]} of {counts[key]}')
    print(f'stops of Navitia added: {counts["stops added"]}')


def check_drop(new, former):
    """Return why a result is refused: rates lower than those of the last run."""
    return [
        f'{kind}: {new.get(kind, 0)} % matched, {rate} % the last time'
        for kind, rate in former.items()
        if new.get(kind, 0) < rate - MAX_DROP
    ]


def load(database_url):
    import psycopg2

    with psycopg2.connect(database_url) as connection:
        connection.set_session(readonly=True)

        def rows(query, row_type):
            with connection.cursor() as cursor:
                cursor.execute(query)
                return [row_type(*row) for row in cursor]

        return (
            rows(STOPS_QUERY, Stop),
            rows(LINES_QUERY, Line),
            rows(ACCESS_QUERY, AccessStop),
        )


def navitia_of(stops, lines, access_stops):
    """Join the Navitia network and the access stops outside its regions."""
    known = {stop.navitia_id for stop in stops}
    missing = [
        Stop(a.navitia_id, a.name, a.lon, a.lat, ())
        for a in access_stops
        if a.navitia_id not in known
    ]
    return Navitia(stops + missing, lines)


def discard(features):
    for _ in features:
        pass


def main(osm_dir, matched_dir, *options):
    paths = [os.path.join(osm_dir, f'{kind}.geojsonl') for kind in ('lines', 'stops')]
    for path in paths:
        if not os.path.exists(path):
            sys.exit(f'{path} is missing: run the osm step first')
    stops, lines, access_stops = load(os.environ['DATABASE_URL'])
    if not stops or not lines:
        sys.exit(
            'no Navitia stop or line in the database: run '
            '`update_navitia_stopareas production.ini --map-only` first'
        )
    print(f'Navitia: {len(stops)} stop areas, {len(lines)} lines')
    navitia = navitia_of(stops, lines, access_stops)

    counts = Counter()
    results = (
        match_lines(read(paths[0]), navitia, counts),
        match_stops(read(paths[1]), navitia, access_stops, counts),
    )
    dry_run = '--dry-run' in options
    names = ('lines.geojsonl', 'stops.geojsonl')
    os.makedirs(matched_dir, exist_ok=True)
    for name, features in zip(names, results, strict=True):
        if dry_run:
            discard(features)
        else:
            write(os.path.join(matched_dir, name + '.new'), features)
    report(counts)

    report_path = os.path.join(matched_dir, 'report.json')
    former = {}
    if os.path.exists(report_path):
        with open(report_path, encoding='utf-8') as source:
            former = json.load(source)
    reasons = check_drop(rates(counts), former)
    if reasons:
        print('Fewer matches than the last time: ' + '; '.join(reasons))
        if os.environ.get('FORCE') != '1' and not dry_run:
            sys.exit('nothing written (FORCE=1 to accept it)')
    if dry_run:
        print('Dry run: nothing written')
        return
    for name in names:
        path = os.path.join(matched_dir, name)
        os.replace(path + '.new', path)
    with open(report_path, 'w', encoding='utf-8') as target:
        json.dump(rates(counts), target)


if __name__ == '__main__':
    main(*sys.argv[1:])
