"""Record whether a link checked was redirected by permanent redirections only.

Revision ID: c7e1a4f29b3d
Revises: a45ae5a79a85
Create Date: 2026-12-03 12:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'c7e1a4f29b3d'
down_revision = 'a45ae5a79a85'
branch_labels = None
depends_on = None


def upgrade():
    # 301/308 only, or not (302, 307...): a moderator replacing a link that
    # moved confirms a temporary redirection (see c2corg_api.linkcheck.replace);
    # NULL until the link is checked again
    op.add_column(
        'link_checks',
        sa.Column('permanent', sa.Boolean(), nullable=True),
        schema='guidebook',
    )


def downgrade():
    op.drop_column('link_checks', 'permanent', schema='guidebook')
