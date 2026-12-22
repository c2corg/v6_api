"""Add public view count to outings.

Revision ID: c4e9a2f7d1b3
Revises: 2d710311ac56
Create Date: 2026-12-22 10:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'c4e9a2f7d1b3'
down_revision = '2d710311ac56'
branch_labels = None
depends_on = None


def upgrade():
    # a versioned attribute of the outings, as `disable_comments`: the views
    # of the existing outings are private, as for the new ones. A constant
    # default: no rewrite of the tables (PostgreSQL >= 11).
    for table in ('outings', 'outings_archives'):
        op.add_column(
            table,
            sa.Column(
                'public_view_count',
                sa.Boolean(),
                nullable=False,
                server_default='false',
            ),
            schema='guidebook',
        )


def downgrade():
    for table in ('outings', 'outings_archives'):
        op.drop_column(table, 'public_view_count', schema='guidebook')
