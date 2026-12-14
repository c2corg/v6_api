"""Keep the label of the links to other sites (None: the address written alone).

The text of the link, so that the moderators see what it was meant to lead
to; None for an address written alone, which the texts now show as a link.
Filled by rebuild_image_embeds.

Revision ID: c4e8a2f6d1b3
Revises: a3d7e5c9b2f1
Create Date: 2026-12-07 18:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'c4e8a2f6d1b3'
down_revision = 'a3d7e5c9b2f1'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        'external_links',
        sa.Column('label', sa.String(length=300), nullable=True),
        schema='guidebook',
    )


def downgrade():
    op.drop_column('external_links', 'label', schema='guidebook')
