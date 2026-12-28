"""Add the stops and lines of Navitia matched with those of the map.

Revision ID: c7e2b9a41d86
Revises: a4d9c2e7f5b1
Create Date: 2026-12-28 12:00:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = 'c7e2b9a41d86'
down_revision = 'a4d9c2e7f5b1'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'navitia_map_stops',
        sa.Column('navitia_id', sa.String(), nullable=False),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('region', sa.String(), nullable=False),
        sa.Column('lon', sa.Float(), nullable=False),
        sa.Column('lat', sa.Float(), nullable=False),
        sa.Column('line_ids', postgresql.ARRAY(sa.String()), nullable=False),
        sa.PrimaryKeyConstraint('navitia_id'),
        schema='guidebook',
    )
    op.create_table(
        'navitia_map_lines',
        sa.Column('navitia_id', sa.String(), nullable=False),
        sa.Column('code', sa.String(), nullable=False),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('network', sa.String(), nullable=False),
        sa.Column('mode', sa.String(), nullable=False),
        sa.Column('region', sa.String(), nullable=False),
        sa.PrimaryKeyConstraint('navitia_id'),
        schema='guidebook',
    )


def downgrade():
    op.drop_table('navitia_map_lines', schema='guidebook')
    op.drop_table('navitia_map_stops', schema='guidebook')
