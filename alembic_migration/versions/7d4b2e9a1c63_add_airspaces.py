"""Add the airspaces, harvested from openAIP (c2corg/c2c_ui#5359).

The airspaces of the Alps countries that matter to free flight, below FL195,
harvested weekly by c2corg_api.airspaces.openaip. The columns are documented
on the ORM model (models/airspace.py).

Revision ID: 7d4b2e9a1c63
Revises: e5b2d8f1a4c6
Create Date: 2026-12-21 14:00:00.000000

"""

import sqlalchemy as sa
from alembic import op
from geoalchemy2 import Geometry

# revision identifiers, used by Alembic.
revision = '7d4b2e9a1c63'
down_revision = 'e5b2d8f1a4c6'
branch_labels = None
depends_on = None


def upgrade():
    # created empty: filled by the harvester openaip.airspaces
    op.create_table(
        'airspaces',
        sa.Column('country', sa.Text(), nullable=False),
        sa.Column('openaip_id', sa.Text(), nullable=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('type', sa.SmallInteger(), nullable=False),
        sa.Column('icao_class', sa.SmallInteger(), nullable=True),
        sa.Column('lower_value', sa.Integer(), nullable=True),
        sa.Column('lower_unit', sa.SmallInteger(), nullable=True),
        sa.Column('lower_datum', sa.SmallInteger(), nullable=True),
        sa.Column('upper_value', sa.Integer(), nullable=True),
        sa.Column('upper_unit', sa.SmallInteger(), nullable=True),
        sa.Column('upper_datum', sa.SmallInteger(), nullable=True),
        sa.Column(
            'geom',
            Geometry(geometry_type='MULTIPOLYGON', srid=3857, spatial_index=False),
            nullable=False,
        ),
        sa.Column('source_updated_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            'updated_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('country', 'openaip_id'),
        schema='guidebook',
    )
    op.execute(
        'CREATE INDEX airspaces_geom_idx ON guidebook.airspaces USING gist (geom)'
    )


def downgrade():
    op.drop_table('airspaces', schema='guidebook')
