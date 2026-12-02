"""The transport hubs of a town: where a search starts from.

A town does not start from its centre on foot (what Navitia does for an
administrative region without main stop areas), but from the stop areas where
the most lines stop, of all modes. They are found in the answer of Navitia's
`coords/{lon;lat}/stop_areas?depth=3` (the stop areas around the centre of
the town with their lines), first with the stop areas served by more than
buses (HUB_MODES), then, for a small town without any, with all of them.

The stop areas of a hub (the train station, the bus station beside it...) are
grouped when closer than GROUP_RADIUS. The hubs of at least MIN_LINES lines
are proposed, at most MAX_HUBS, always at least the best one.
"""

from dataclasses import dataclass, field

from c2corg_api.itinevert.reachability import distance

# more than 10 lines
MIN_LINES = 11
MAX_HUBS = 6
GROUP_RADIUS = 200  # meters
# the radius around the centre of the town
SEARCH_RADIUS = 4000  # meters
# the physical modes of the hubs: the stop areas served by buses only are
# fetched for a town without any of these
HUB_MODES = (
    'Train',
    'LocalTrain',
    'LongDistanceTrain',
    'RapidTransit',
    'Metro',
    'Tramway',
    'Coach',
    'Funicular',
)


def hub_modes_filter() -> str:
    """Return the Navitia filter of the stop areas served by a HUB_MODES mode."""
    return ' or '.join(f'physical_mode.id=physical_mode:{mode}' for mode in HUB_MODES)


@dataclass
class Hub:
    # the stop area of the hub with the most lines: the origin of a search
    stop_area_id: str
    name: str
    lon: float
    lat: float
    lines: int
    # the number of lines per physical mode
    modes: dict[str, int] = field(default_factory=dict)
    stop_area_ids: list[str] = field(default_factory=list)
    # from the centre of the town
    distance: float = 0

    def to_dict(self):
        return {
            'id': self.stop_area_id,
            'name': self.name,
            'lon': self.lon,
            'lat': self.lat,
            'lines': self.lines,
            'modes': self.modes,
        }


def _in_town(stop_area, insee):
    return any(
        admin.get('insee') == insee
        for admin in stop_area.get('administrative_regions', [])
    )


def _coord(stop_area):
    return float(stop_area['coord']['lon']), float(stop_area['coord']['lat'])


def rank_hubs(
    stop_areas: list[dict], insee: str, centre: tuple[float, float]
) -> list[Hub]:
    """Return the hubs of a town from the stop areas of a Navitia answer.

    The most lines first, the closest to the centre first on a tie.
    """
    in_town = [s for s in stop_areas if _in_town(s, insee) and 'coord' in s]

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

    hubs = []
    for members in groups.values():
        lines = {}
        for i in members:
            for line in in_town[i].get('lines', []):
                lines[line['id']] = line
        modes: dict[str, int] = {}
        for line in lines.values():
            for mode in line.get('physical_modes', []):
                modes[mode['name']] = modes.get(mode['name'], 0) + 1
        best = max(members, key=lambda i: len(in_town[i].get('lines', [])))
        lon, lat = coords[best]
        hubs.append(
            Hub(
                stop_area_id=in_town[best]['id'],
                name=in_town[best]['name'],
                lon=lon,
                lat=lat,
                lines=len(lines),
                modes=modes,
                stop_area_ids=[in_town[i]['id'] for i in members],
                distance=distance(lon, lat, *centre),
            )
        )
    hubs.sort(key=lambda h: (-h.lines, h.distance))
    return hubs


def select_hubs(
    hubs: list[Hub], min_lines: int = MIN_LINES, max_hubs: int = MAX_HUBS
) -> list[Hub]:
    """Return the hubs proposed.

    At least min_lines lines, at most max_hubs, at least the best one when
    there is one.
    """
    selected = [h for h in hubs if h.lines >= min_lines][:max_hubs]
    return selected or hubs[:1]
