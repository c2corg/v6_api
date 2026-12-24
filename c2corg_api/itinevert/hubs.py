"""The exit gates of a town: where a search starts from.

A search starts from the places where one leaves the town by public
transport: its railway stations and coach stations, not its metro or its
buses (what Navitia does for an administrative region without main stop
areas is to start on foot from its centre). They are found in the answer of
Navitia's `coords/{lon;lat}/stop_areas?depth=3` (the stop areas around the
centre of the zone with their lines), served by a GATE_MODES mode.

The stop areas of a gate (the train station, the bus station beside it...)
are grouped when closer than GROUP_RADIUS. The value of a group is its number
of distinct exit lines. The groups are taken by decreasing value (select_gates):

- at least max(GATE_MIN_LINES, GATE_RELATIVE x the lines of the best group);
- less than GATE_OVERLAP of its lines already served by the gates taken
  (the coach stops of a network all along a town, the bus station beside a
  station that was not grouped with it);
- when closer than GATE_SEPARATION to a gate taken, less than
  GATE_NEW_LINES_OVERLAP of its lines already served (a station beside
  another one is a gate when it brings its own lines);
- at most MAX_GATES.

A town without any gate falls back on its other stop areas (select_hubs).

In the Ile-de-France coverage the long-distance lines (TGV, Intercites) are
missing: they are in another coverage (SUPPLEMENTS), whose stop areas are
added to the groups by their position.

For an address, the gates are ordered by order_hubs: the lines, discounted by
the distance.
"""

from dataclasses import dataclass, field

from c2corg_api.itinevert.reachability import distance

# the fallback: more than 10 lines
MIN_LINES = 11
MAX_HUBS = 6
GROUP_RADIUS = 200  # meters
# the radius around the centre of the town of the fallback
SEARCH_RADIUS = 4000  # meters
# the physical modes of the exit gates
GATE_MODES = (
    'Train',
    'LocalTrain',
    'LongDistanceTrain',
    'RapidTransit',
    'Coach',
)
# the radius around the centre of the zone, widened when there is no gate
GATE_RADIUS = 5000  # meters
GATE_WIDE_RADIUS = 15000  # meters
GATE_MIN_LINES = 2
# a gate has at least this part of the lines of the best one
GATE_RELATIVE = 0.1
# a group closer than this to a gate is a duplicate of it when GATE_NEW_LINES_OVERLAP
# of its lines are already served: a nearby group with mostly new lines is a gate
GATE_SEPARATION = 1000  # meters
GATE_NEW_LINES_OVERLAP = 0.5
MAX_GATES = 8
# a gate is not one when this part of its lines are already served
GATE_OVERLAP = 0.9
# the order for an address: lines / (1 + distance / RANK_DISTANCE)
RANK_DISTANCE = 3000  # meters
# a gate already searched is first when its score is this part of the best
CACHED_TOLERANCE = 0.8
# the coverages missing the long-distance lines: the coverage that has them
SUPPLEMENTS = {'fr-idf': 'fr-ne'}
# in a supplement, only the national lines of the stop areas of the national
# operator count (its stop areas of the regional lines are the regional ones)
SUPPLEMENT_STOP_AREA = 'stop_area:SNC:'
SUPPLEMENT_NETWORK = 'SNCF'
# the railway modes: a gate is named after its stop area served by one
RAIL_MODES = ('Train', 'LocalTrain', 'LongDistanceTrain', 'RapidTransit')


def modes_filter(modes=GATE_MODES) -> str:
    """Return the Navitia filter of the stop areas served by one of the modes."""
    return ' or '.join(f'physical_mode.id=physical_mode:{mode}' for mode in modes)


@dataclass
class Hub:
    # the stop area of the hub: the origin of a search
    stop_area_id: str
    name: str
    lon: float
    lat: float
    lines: int
    # the number of lines per physical mode
    modes: dict[str, int] = field(default_factory=dict)
    stop_area_ids: list[str] = field(default_factory=list)
    # from the centre of the zone
    distance: float = 0
    # the lines counted, to compare the hubs
    line_ids: list[str] = field(default_factory=list)
    # the page of the town that chose it (an article): None for a gate of the
    # rule
    page: int | None = None

    def to_dict(self, distance=None):
        """Return the hub for the API: `distance` is the one to the address."""
        answer = {
            'id': self.stop_area_id,
            'name': self.name,
            'lon': self.lon,
            'lat': self.lat,
            'lines': self.lines,
            'modes': self.modes,
        }
        if self.page is not None:
            answer['page'] = self.page
        if distance is not None:
            answer['distance'] = round(distance)
        return answer


def _in_town(stop_area, insee):
    return any(
        admin.get('insee') == insee
        for admin in stop_area.get('administrative_regions', [])
    )


def _coord(stop_area):
    return float(stop_area['coord']['lon']), float(stop_area['coord']['lat'])


def _mode(physical_mode):
    return physical_mode['id'].split(':')[-1]


def supplement_stop_areas(stop_areas: list[dict]) -> list[dict]:
    """Return the long-distance part of the stop areas of a SUPPLEMENTS coverage.

    The stop areas of the national operator, with its own lines only: the
    regional lines are already in the coverage of the town.
    """
    found = []
    for stop_area in stop_areas:
        if not stop_area.get('id', '').startswith(SUPPLEMENT_STOP_AREA):
            continue
        lines = [
            line
            for line in stop_area.get('lines', [])
            if line.get('network', {}).get('name') == SUPPLEMENT_NETWORK
        ]
        if lines:
            found.append({**stop_area, 'lines': lines, 'supplement': True})
    return found


def rank_hubs(
    stop_areas: list[dict],
    centre: tuple[float, float],
    insee: str | None = None,
    modes: tuple[str, ...] | None = GATE_MODES,
) -> list[Hub]:
    """Return the groups of stop areas of a Navitia answer, as hubs.

    Only the lines of the physical modes (all of them when None), of the stop
    areas of the town when an insee is given. The most lines first, the
    closest to the centre first on a tie.
    """

    def lines_of(stop_area):
        return [
            line
            for line in stop_area.get('lines', [])
            if modes is None or any(_mode(m) in modes for m in line['physical_modes'])
        ]

    in_town = [
        s
        for s in stop_areas
        if 'coord' in s and (insee is None or _in_town(s, insee)) and lines_of(s)
    ]

    # the groups of stop areas closer than GROUP_RADIUS to one another
    parent = list(range(len(in_town)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    coords = [_coord(s) for s in in_town]
    for i in range(len(in_town)):
        for j in range(i):
            if distance(*coords[i], *coords[j]) < GROUP_RADIUS:
                parent[root(i)] = root(j)
    groups: dict[int, list[int]] = {}
    for i in range(len(in_town)):
        groups.setdefault(root(i), []).append(i)

    def is_station(i):
        return modes is not None and any(
            _mode(m) in RAIL_MODES
            for line in lines_of(in_town[i])
            for m in line['physical_modes']
        )

    hubs = []
    for members in groups.values():
        lines = {}
        for i in members:
            for line in lines_of(in_town[i]):
                lines[line['id']] = line
        counted: dict[str, int] = {}
        for line in lines.values():
            for mode in line['physical_modes']:
                if modes is None or _mode(mode) in modes:
                    counted[mode['name']] = counted.get(mode['name'], 0) + 1
        # the stop area of the origin and the name: of the coverage of the
        # town rather than a supplement, the railway station when there is
        # one, then the most lines
        best = max(
            members,
            key=lambda i: (
                not in_town[i].get('supplement'),
                is_station(i),
                len(lines_of(in_town[i])),
            ),
        )
        lon, lat = coords[best]
        hubs.append(
            Hub(
                stop_area_id=in_town[best]['id'],
                name=in_town[best]['name'],
                lon=lon,
                lat=lat,
                lines=len(lines),
                modes=counted,
                stop_area_ids=[in_town[i]['id'] for i in members],
                distance=distance(lon, lat, *centre),
                line_ids=sorted(lines),
            )
        )
    hubs.sort(key=lambda h: (-h.lines, h.distance))
    return hubs


def select_gates(
    hubs: list[Hub],
    min_lines: int = GATE_MIN_LINES,
    relative: float = GATE_RELATIVE,
    separation: float = GATE_SEPARATION,
    max_gates: int = MAX_GATES,
    overlap: float = GATE_OVERLAP,
    near_overlap: float = GATE_NEW_LINES_OVERLAP,
) -> list[Hub]:
    """Return the exit gates among hubs sorted by decreasing lines."""
    if not hubs:
        return []
    threshold = max(min_lines, relative * hubs[0].lines)
    gates: list[Hub] = []
    served: set[str] = set()
    for hub in hubs:
        if len(gates) >= max_gates or hub.lines < threshold:
            break
        lines = set(hub.line_ids)
        shared = len(lines & served) / len(lines) if lines else 0
        if shared >= overlap:
            continue
        # near a gate, a group is kept for its own lines only
        near = any(distance(hub.lon, hub.lat, g.lon, g.lat) < separation for g in gates)
        if near and shared >= near_overlap:
            continue
        gates.append(hub)
        served |= lines
    return gates


def select_hubs(
    hubs: list[Hub], min_lines: int = MIN_LINES, max_hubs: int = MAX_HUBS
) -> list[Hub]:
    """Return the fallback hubs of a town without gate.

    At least min_lines lines, at most max_hubs, at least the best one when
    there is one.
    """
    selected = [h for h in hubs if h.lines >= min_lines][:max_hubs]
    return selected or hubs[:1]


def order_hubs(
    hubs: list[Hub],
    lon: float,
    lat: float,
    cached: dict[str, bool] | None = None,
    rank_distance: float = RANK_DISTANCE,
    tolerance: float = CACHED_TOLERANCE,
) -> list[tuple[Hub, float]]:
    """Return (hub, distance to the address) by decreasing score.

    The score is lines / (1 + distance / rank_distance). A hub already
    searched (cached by id) goes first when its score is at least tolerance
    of the best one: an immediate answer.
    """
    scored = []
    for hub in hubs:
        d = distance(hub.lon, hub.lat, lon, lat)
        scored.append((hub.lines / (1 + d / rank_distance), hub, d))
    scored.sort(key=lambda x: -x[0])
    if scored and cached and not cached.get(scored[0][1].stop_area_id):
        best = scored[0][0]
        for k, (score, hub, _) in enumerate(scored):
            if score < tolerance * best:
                break
            if cached.get(hub.stop_area_id):
                scored.insert(0, scored.pop(k))
                break
    return [(hub, d) for _, hub, d in scored]
