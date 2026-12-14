"""Count the inconclusive answers of the hosts of the link checker.

Revision ID: a45ae5a79a85
Revises: a3f7c2e9b14d
Create Date: 2026-11-29 18:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'a45ae5a79a85'
down_revision = 'a3f7c2e9b14d'
branch_labels = None
depends_on = None


def upgrade():
    # a host that keeps answering nothing conclusive (403 to robots...) is
    # asked again later and later (see c2corg_api.linkcheck.checker)
    op.add_column(
        'link_hosts',
        sa.Column(
            'inconclusive', sa.SmallInteger(), server_default='0', nullable=False
        ),
        schema='guidebook',
    )


def downgrade():
    op.drop_column('link_hosts', 'inconclusive', schema='guidebook')
