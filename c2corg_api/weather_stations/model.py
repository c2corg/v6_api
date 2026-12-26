"""What a harvester gives: a station and its observations, in common units.

The meaning of each field, and what goes in `extra`: docs/weather-stations.md.
Nothing of a reading which is stored is lost: it is in a column or in `extra`.
The sources finer than an hour are stored as one row an hour: the other readings
are not stored (weather_stations.feeds).
"""

from dataclasses import dataclass, field, fields
from datetime import datetime

AUTOMATIC, MANUAL = 'automatic', 'manual'

SENSORS = ('snow_depth', 'temperature', 'wind', 'humidity', 'precipitation')

# out of these, a value is suspect: kept, but neither drawn nor summed up
PLAUSIBLE = {
    'snow_depth': (0, 1000),
    'snow_depth_checked': (0, 1000),
    'new_snow': (0, 300),
    'temperature': (-50, 45),
    'temperature_min': (-50, 45),
    'temperature_max': (-50, 45),
    'wind_speed': (0, 75),
    'wind_direction': (0, 360),
    'wind_gust': (0, 100),
    'wind_gust_direction': (0, 360),
    'humidity': (0, 100),
    'precipitation_1h': (0, 200),
}
VARIABLES = tuple(PLAUSIBLE)


def station_id(provider, code):
    return f'{provider}:{code}'


@dataclass(frozen=True)
class Station:
    provider: str
    code: str
    name: str
    country: str
    # WGS84
    lon: float
    lat: float
    elevation: int | None
    attribution: str
    license: str
    network: str | None = None
    kind: str = AUTOMATIC
    sensors: tuple = ()
    metadata_url: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def id(self):
        return station_id(self.provider, self.code)


@dataclass(frozen=True)
class Observation:
    station_id: str
    # aware: a time without a zone is refused
    time: datetime
    snow_depth: float | None = None
    snow_depth_checked: float | None = None
    new_snow: float | None = None
    new_snow_hours: int | None = None
    temperature: float | None = None
    temperature_min: float | None = None
    temperature_max: float | None = None
    wind_speed: float | None = None
    wind_direction: int | None = None
    wind_gust: float | None = None
    wind_gust_direction: int | None = None
    humidity: float | None = None
    precipitation_1h: float | None = None
    # the variables the provider doubts; the implausible ones are added
    suspect: frozenset = frozenset()
    extra: dict | None = None

    def __post_init__(self):
        if self.time.tzinfo is None:
            raise ValueError(f'{self.station_id}: {self.time} has no time zone')

    @property
    def empty(self):
        return not self.extra and all(getattr(self, name) is None for name in VARIABLES)

    def all_suspect(self):
        """Return the doubtful variables, sorted: the provider's and ours."""
        implausible = {
            name
            for name, (low, high) in PLAUSIBLE.items()
            if (value := getattr(self, name)) is not None and not low <= value <= high
        }
        return sorted(implausible | self.suspect)


OBSERVATION_COLUMNS = tuple(f.name for f in fields(Observation))
