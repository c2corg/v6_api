"""Avalanche region polygons (c2corg/v6_api#2684, #2685).

The micro-region polygons of the EAWS services (gitlab.com/eaws/eaws-regions,
harvested weekly by avalanche_bulletins.region_polygons), served by the API
so that "which avalanche region is a route/outing in" (#2685) can be
answered server-side with PostGIS (`ST_Intersects`), not by the UI.

`start_date`/`end_date` are half-open (valid `start_date <= day < end_date`):
a region re-cut between seasons keeps its former polygon, a past day needs
it. `names`, `country`, `source` are documented on the ORM model
(models/avalanche_region.py).

Revision ID: b3f0c6a2d7e1
Revises: cd37b5fe8bad
Create Date: 2026-12-14 20:00:00.000000

"""

import geoalchemy2
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = 'b3f0c6a2d7e1'
down_revision = 'cd37b5fe8bad'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'avalanche_regions',
        sa.Column('region_id', sa.Text(), nullable=False),
        sa.Column('start_date', sa.Date(), nullable=False, server_default='1900-01-01'),
        sa.Column('end_date', sa.Date(), nullable=True),
        sa.Column(
            'names',
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default='{}',
        ),
        sa.Column('country', sa.Text(), nullable=False),
        sa.Column('source', sa.Text(), nullable=False),
        sa.Column(
            'geom',
            geoalchemy2.types.Geometry(geometry_type='MULTIPOLYGON', srid=3857),
            nullable=False,
        ),
        sa.Column(
            'geom_simplified',
            geoalchemy2.types.Geometry(geometry_type='MULTIPOLYGON', srid=3857),
            nullable=False,
        ),
        sa.Column(
            'updated_at',
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text('now()'),
        ),
        sa.PrimaryKeyConstraint('region_id', 'start_date'),
        schema='guidebook',
    )
    op.create_index(
        'ix_guidebook_avalanche_regions_country',
        'avalanche_regions',
        ['country'],
        schema='guidebook',
    )
    op.create_index(
        'ix_guidebook_avalanche_regions_source',
        'avalanche_regions',
        ['source'],
        schema='guidebook',
    )


def downgrade():
    op.drop_table('avalanche_regions', schema='guidebook')
