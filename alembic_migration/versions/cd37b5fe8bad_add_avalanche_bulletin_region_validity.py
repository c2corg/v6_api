"""Add the validity of the bulletin to avalanche_bulletin_regions.

Revision ID: cd37b5fe8bad
Revises: 81dde63874b1
Create Date: 2026-12-14 20:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'cd37b5fe8bad'
down_revision = '81dde63874b1'
branch_labels = None
depends_on = None


def upgrade():
    # nullable: backfilled from the bulletin FK below, written by
    # store._save_region from then on. A row whose bulletin was already
    # pruned (store.prune_superseded, `bulletin` set NULL) has nothing to
    # backfill from and keeps NULL: its validity is unknown, so it is never
    # current (the latest danger of /avalanche/days treats a NULL valid_end as
    # stale, the same as an over one).
    op.add_column(
        'avalanche_bulletin_regions',
        sa.Column('valid_start', sa.DateTime(timezone=True), nullable=True),
        schema='guidebook',
    )
    op.add_column(
        'avalanche_bulletin_regions',
        sa.Column('valid_end', sa.DateTime(timezone=True), nullable=True),
        schema='guidebook',
    )
    op.execute(
        """
        UPDATE guidebook.avalanche_bulletin_regions r
        SET valid_start = b.valid_start, valid_end = b.valid_end
        FROM guidebook.avalanche_bulletins b
        WHERE r.bulletin = b.id
        """
    )


def downgrade():
    op.drop_column('avalanche_bulletin_regions', 'valid_end', schema='guidebook')
    op.drop_column('avalanche_bulletin_regions', 'valid_start', schema='guidebook')
