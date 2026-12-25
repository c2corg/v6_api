from geoalchemy2 import Geometry
from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, REAL

from c2corg_api.models import Base, schema

AUTOVACUUM = {
    'autovacuum_vacuum_scale_factor': 0.02,
    'autovacuum_analyze_scale_factor': 0.02,
}


class WeatherStation(Base):
    """A weather station of a provider (docs/weather-stations.md).

    Harvested (c2corg_api.weather_stations), never edited: outside the wiki
    tables, as the avalanche regions.
    """

    __tablename__ = 'weather_stations'

    # '<provider>:<code>': 'meteofrance:06073005', 'arpa_piemonte:PIE_001'
    id = Column(Text, primary_key=True)
    # who we get the data from
    provider = Column(Text, nullable=False)
    # the code of the provider, as published (leading zeros kept)
    code = Column(Text, nullable=False)
    # who runs the station when the provider relays several networks (ARPA
    # Piemonte: 'PIE', 'LIG', 'VDA'), else null
    network = Column(Text)
    name = Column(Text, nullable=False)
    # ISO 3166-1 alpha-2
    country = Column(Text, nullable=False)
    geom = Column(
        Geometry(geometry_type='POINT', srid=3857, spatial_index=False),
        nullable=False,
    )
    # metres; null when the provider gives none
    elevation = Column(Integer)
    # 'automatic', or 'manual': read by an observer, once or twice a day
    kind = Column(Text, nullable=False, server_default='automatic')
    # what it measures: names of weather_stations.model.SENSORS
    sensors = Column(ARRAY(Text), nullable=False, server_default='{}')
    # the page or the PDF of the provider about the station
    metadata_url = Column(Text)
    # to show with any of its data
    attribution = Column(Text, nullable=False)
    license = Column(Text, nullable=False)
    # what the provider says of the station and has no column, under its names
    extra = Column(JSONB, nullable=False, server_default='{}')
    # {variable: {"value", "time"}}: each with its own time, since a sensor
    # may stop hours or months before the others
    latest = Column(JSONB, nullable=False, server_default='{}')
    last_observation = Column(DateTime(timezone=True))
    updated_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "kind IN ('automatic', 'manual')", name='weather_stations_kind_check'
        ),
        Index('weather_stations_geom_idx', 'geom', postgresql_using='gist'),
        {'schema': schema},
    )


class WeatherObservation(Base):
    """What a station measured at a time, at the cadence of its provider.

    The columns are what is compared, drawn and searched, in one unit and one
    meaning for all the providers (docs/weather-stations.md); `extra` has the
    rest of the record, under the names and in the units of the provider.
    """

    __tablename__ = 'weather_observations'

    station_id = Column(
        Text,
        ForeignKey(schema + '.weather_stations.id', ondelete='CASCADE'),
        primary_key=True,
    )
    # the end of the measure, whatever the time zone of the provider
    time = Column(DateTime(timezone=True), primary_key=True)
    # cm, total on the ground: the reading of the sensor (or of the observer)
    snow_depth = Column(REAL)
    # cm, the reading of the day checked by the provider, when it publishes one
    # beside the sensor's (ARPA Piemonte, 08:00)
    snow_depth_checked = Column(REAL)
    # cm, measured over the `new_snow_hours` before `time`; never computed
    new_snow = Column(REAL)
    new_snow_hours = Column(SmallInteger)
    # degrees C: at `time`, then the extremes of the hour before
    temperature = Column(REAL)
    temperature_min = Column(REAL)
    temperature_max = Column(REAL)
    # m/s, and degrees the wind comes from; the gust is the max of the hour
    wind_speed = Column(REAL)
    wind_direction = Column(SmallInteger)
    wind_gust = Column(REAL)
    wind_gust_direction = Column(SmallInteger)
    # %
    humidity = Column(REAL)
    # mm over the hour before `time`: the rows of less than an hour apart
    # overlap, a sum takes one row an hour
    precipitation_1h = Column(REAL)
    # the columns whose value is doubtful, for the provider or for our checks:
    # the value is kept, the charts and the summaries leave it out
    suspect = Column(ARRAY(Text))
    # none_as_null: None is the NULL of SQL, not the null of JSON
    extra = Column(JSONB(none_as_null=True))

    __table_args__ = (
        CheckConstraint(
            '(new_snow IS NULL) = (new_snow_hours IS NULL)',
            name='weather_observations_new_snow_check',
        ),
        # with the default 20 %, the rows pruned in some three days would wait for
        # a vacuum before their space is used again
        {'schema': schema, 'postgresql_with': AUTOVACUUM},
    )


class WeatherObservationDay(Base):
    """The summary of a station on a day (Europe/Paris), kept forever.

    From weather_observations, before they are pruned, or from the daily
    archive of a provider (`source`).
    """

    __tablename__ = 'weather_observation_days'

    station_id = Column(
        Text,
        ForeignKey(schema + '.weather_stations.id', ondelete='CASCADE'),
        primary_key=True,
    )
    day = Column(Date, primary_key=True)
    # 'observations': computed from them; 'archive': the provider's own
    source = Column(Text, nullable=False, server_default='observations')
    # how many observations it is from: a partial day is one with few
    observations = Column(SmallInteger)
    # cm: the reading of the morning (the checked one first), the extremes
    snow_depth = Column(REAL)
    snow_depth_min = Column(REAL)
    snow_depth_max = Column(REAL)
    # cm in 24 h, measured by the provider: never computed from the depth
    new_snow_24h = Column(REAL)
    temperature_min = Column(REAL)
    temperature_max = Column(REAL)
    temperature_mean = Column(REAL)
    wind_speed_mean = Column(REAL)
    wind_speed_max = Column(REAL)
    # degrees: the one of the 16 compass sectors the wind came from the longest,
    # calms aside
    wind_direction_main = Column(REAL)
    # %: of the day, the wind from that sector (steady or shifting), and calm
    wind_direction_main_share = Column(REAL)
    wind_calm_share = Column(REAL)
    wind_gust_max = Column(REAL)
    humidity_mean = Column(REAL)
    precipitation = Column(REAL)
    # none_as_null: None is the NULL of SQL, not the null of JSON
    extra = Column(JSONB(none_as_null=True))

    __table_args__ = (
        CheckConstraint(
            "source IN ('observations', 'archive')",
            name='weather_observation_days_source_check',
        ),
        {'schema': schema},
    )
