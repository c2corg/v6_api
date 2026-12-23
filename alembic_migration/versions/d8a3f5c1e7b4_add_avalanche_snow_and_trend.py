"""Add the snow figures of the avalanche regions and the trend of the danger.

Revision ID: d8a3f5c1e7b4
Revises: c4e9a2f7b1d3
Create Date: 2026-12-22 20:00:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = 'd8a3f5c1e7b4'
down_revision = 'c4e9a2f7b1d3'
branch_labels = None
depends_on = None


def upgrade():
    # no data here: the rows harvested before are filled by
    # c2corg_api/scripts/jobs/backfill_avalanche_days.py
    op.add_column(
        'avalanche_bulletin_regions',
        sa.Column('trend', sa.Text(), nullable=True),
        schema='guidebook',
    )
    op.create_table(
        'avalanche_region_snow',
        sa.Column('region_id', sa.Text(), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('region_keys', postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column('new_snow', postgresql.JSONB(), nullable=True),
        sa.Column('new_snow_forecast', sa.Boolean(), nullable=True),
        sa.Column('new_snow_publication_time', sa.DateTime(timezone=True)),
        sa.Column('depth', postgresql.JSONB(), nullable=True),
        sa.Column('limit_north', sa.SmallInteger(), nullable=True),
        sa.Column('limit_south', sa.SmallInteger(), nullable=True),
        sa.Column('cover_publication_time', sa.DateTime(timezone=True)),
        sa.Column(
            'updated_at',
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('region_id', 'day'),
        schema='guidebook',
    )
    op.create_index(
        'ix_guidebook_avalanche_region_snow_region_keys',
        'avalanche_region_snow',
        ['region_keys'],
        schema='guidebook',
        postgresql_using='gin',
    )
    op.create_index(
        'ix_guidebook_avalanche_region_snow_day',
        'avalanche_region_snow',
        ['day'],
        schema='guidebook',
    )


def downgrade():
    op.drop_table('avalanche_region_snow', schema='guidebook')
    op.drop_column('avalanche_bulletin_regions', 'trend', schema='guidebook')
