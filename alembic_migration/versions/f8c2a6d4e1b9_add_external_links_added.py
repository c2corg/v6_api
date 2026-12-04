"""Record when and by whom a link to another site was added to a text.

Revision ID: f8c2a6d4e1b9
Revises: e4b9c2d7a1f6
Create Date: 2026-12-04 12:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'f8c2a6d4e1b9'
down_revision = 'e4b9c2d7a1f6'
branch_labels = None
depends_on = None


def upgrade():
    # nullable, no default: instant; the links already there stay NULL
    # (added before this was recorded)
    op.add_column(
        'external_links',
        sa.Column('added_at', sa.DateTime(timezone=True), nullable=True),
        schema='guidebook',
    )
    op.add_column(
        'external_links',
        sa.Column('added_by', sa.Integer(), nullable=True),
        schema='guidebook',
    )
    op.create_foreign_key(
        'fk_external_links_added_by',
        'external_links',
        'user',
        ['added_by'],
        ['id'],
        source_schema='guidebook',
        referent_schema='users',
        ondelete='SET NULL',
    )
    op.create_index(
        'ix_guidebook_external_links_added_at',
        'external_links',
        ['added_at'],
        unique=False,
        schema='guidebook',
    )


def downgrade():
    op.drop_index(
        'ix_guidebook_external_links_added_at',
        table_name='external_links',
        schema='guidebook',
    )
    op.drop_constraint(
        'fk_external_links_added_by', 'external_links', schema='guidebook'
    )
    op.drop_column('external_links', 'added_by', schema='guidebook')
    op.drop_column('external_links', 'added_at', schema='guidebook')
