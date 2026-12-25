"""Add the weather stations, their observations and their daily summaries.

Harvested from Météo-France, ARPA Piemonte... (c2corg_api.weather_stations,
docs/weather-stations.md). The columns are documented on the ORM models
(models/weather_station.py).

Revision ID: 9c4e7a2b6d18
Revises: d5b8e2f4a9c1
Create Date: 2026-12-24 21:30:00.000000

"""

import sqlalchemy as sa
from alembic import op
from geoalchemy2 import Geometry
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, REAL

# revision identifiers, used by Alembic.
revision = '9c4e7a2b6d18'
down_revision = 'd5b8e2f4a9c1'
branch_labels = None
depends_on = None

STATION = 'guidebook.weather_stations.id'


def upgrade():
    # created empty: filled by the harvesters weather.*
    op.create_table(
        'weather_stations',
        sa.Column('id', sa.Text(), primary_key=True),
        sa.Column('provider', sa.Text(), nullable=False),
        sa.Column('code', sa.Text(), nullable=False),
        sa.Column('network', sa.Text()),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('country', sa.Text(), nullable=False),
        sa.Column(
            'geom',
            Geometry(geometry_type='POINT', srid=3857, spatial_index=False),
            nullable=False,
        ),
        sa.Column('elevation', sa.Integer()),
        sa.Column('kind', sa.Text(), nullable=False, server_default='automatic'),
        sa.Column('sensors', ARRAY(sa.Text()), nullable=False, server_default='{}'),
        sa.Column('metadata_url', sa.Text()),
        sa.Column('attribution', sa.Text(), nullable=False),
        sa.Column('license', sa.Text(), nullable=False),
        sa.Column('extra', JSONB(), nullable=False, server_default='{}'),
        sa.Column('latest', JSONB(), nullable=False, server_default='{}'),
        sa.Column('last_observation', sa.DateTime(timezone=True)),
        sa.Column(
            'updated_at',
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text('now()'),
        ),
        sa.CheckConstraint(
            "kind IN ('automatic', 'manual')", name='weather_stations_kind_check'
        ),
        schema='guidebook',
    )
    op.execute(
        'CREATE INDEX weather_stations_geom_idx '
        'ON guidebook.weather_stations USING gist (geom)'
    )
    op.create_table(
        'weather_observations',
        sa.Column(
            'station_id',
            sa.Text(),
            sa.ForeignKey(STATION, ondelete='CASCADE'),
            primary_key=True,
        ),
        sa.Column('time', sa.DateTime(timezone=True), primary_key=True),
        sa.Column('snow_depth', REAL()),
        sa.Column('snow_depth_checked', REAL()),
        sa.Column('new_snow', REAL()),
        sa.Column('new_snow_hours', sa.SmallInteger()),
        sa.Column('temperature', REAL()),
        sa.Column('temperature_min', REAL()),
        sa.Column('temperature_max', REAL()),
        sa.Column('wind_speed', REAL()),
        sa.Column('wind_direction', sa.SmallInteger()),
        sa.Column('wind_gust', REAL()),
        sa.Column('wind_gust_direction', sa.SmallInteger()),
        sa.Column('humidity', REAL()),
        sa.Column('precipitation_1h', REAL()),
        sa.Column('suspect', ARRAY(sa.Text())),
        sa.Column('extra', JSONB()),
        sa.CheckConstraint(
            '(new_snow IS NULL) = (new_snow_hours IS NULL)',
            name='weather_observations_new_snow_check',
        ),
        schema='guidebook',
        postgresql_with={
            'autovacuum_vacuum_scale_factor': 0.02,
            'autovacuum_analyze_scale_factor': 0.02,
        },
    )
    op.create_table(
        'weather_observation_days',
        sa.Column(
            'station_id',
            sa.Text(),
            sa.ForeignKey(STATION, ondelete='CASCADE'),
            primary_key=True,
        ),
        sa.Column('day', sa.Date(), primary_key=True),
        sa.Column('source', sa.Text(), nullable=False, server_default='observations'),
        sa.Column('observations', sa.SmallInteger()),
        sa.Column('snow_depth', REAL()),
        sa.Column('snow_depth_min', REAL()),
        sa.Column('snow_depth_max', REAL()),
        sa.Column('new_snow_24h', REAL()),
        sa.Column('temperature_min', REAL()),
        sa.Column('temperature_max', REAL()),
        sa.Column('temperature_mean', REAL()),
        sa.Column('wind_speed_mean', REAL()),
        sa.Column('wind_speed_max', REAL()),
        sa.Column('wind_direction_main', REAL()),
        sa.Column('wind_direction_main_share', REAL()),
        sa.Column('wind_calm_share', REAL()),
        sa.Column('wind_gust_max', REAL()),
        sa.Column('humidity_mean', REAL()),
        sa.Column('precipitation', REAL()),
        sa.Column('extra', JSONB()),
        sa.CheckConstraint(
            "source IN ('observations', 'archive')",
            name='weather_observation_days_source_check',
        ),
        schema='guidebook',
    )


def downgrade():
    op.drop_table('weather_observation_days', schema='guidebook')
    op.drop_table('weather_observations', schema='guidebook')
    op.drop_table('weather_stations', schema='guidebook')
