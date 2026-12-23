"""Add the restrictions of the waypoints, harvested from official sources (#2806).

Revision ID: 4f2b8d6e1a93
Revises: 7d4b2e9a1c63
Create Date: 2026-12-15 12:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '4f2b8d6e1a93'
# after the airspaces (#3020), merged first: one head
down_revision = '7d4b2e9a1c63'
branch_labels = None
depends_on = None


def upgrade():
    # created empty: filled by the harvester restrictions.ffvl
    op.create_table(
        'waypoint_restrictions',
        sa.Column('waypoint_id', sa.Integer(), nullable=False),
        sa.Column('source', sa.Text(), nullable=False),
        sa.Column('source_ref', sa.Text(), nullable=False),
        sa.Column('status', sa.Text(), nullable=True),
        sa.Column('restrictions', sa.Text(), nullable=True),
        sa.Column('warnings', sa.Text(), nullable=True),
        sa.Column('alert', sa.Text(), nullable=True),
        sa.Column('source_updated_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ['waypoint_id'], ['guidebook.waypoints.document_id'], ondelete='CASCADE'
        ),
        sa.PrimaryKeyConstraint('waypoint_id', 'source'),
        schema='guidebook',
    )


def downgrade():
    op.drop_table('waypoint_restrictions', schema='guidebook')
