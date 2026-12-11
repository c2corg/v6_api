"""Keep the archived copy proposed for a link to another site (Wayback Machine).

The copy found for a link whose page is gone (dead, parked, taken over...),
what a moderator should look at before using it, when it was looked up, and
the decision of a moderator (the texts link the copy, or no copy is usable).

Revision ID: e6b2d8f4a1c7
Revises: d5a9e3b7f2c4
Create Date: 2026-12-11 12:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'e6b2d8f4a1c7'
down_revision = 'd5a9e3b7f2c4'
branch_labels = None
depends_on = None

COLUMNS = (
    ('archive_url', sa.Text()),
    ('archive_captured_at', sa.DateTime(timezone=True)),
    ('archive_title', sa.String(length=300)),
    ('archive_doubts', sa.String(length=100)),
    ('archive_looked_up_at', sa.DateTime(timezone=True)),
    ('archive_review', sa.String(length=20)),
    ('archive_reviewed_at', sa.DateTime(timezone=True)),
)


def upgrade():
    for name, kind in COLUMNS:
        op.add_column(
            'link_checks', sa.Column(name, kind, nullable=True), schema='guidebook'
        )
    op.add_column(
        'link_checks',
        sa.Column(
            'archive_reviewed_by',
            sa.Integer(),
            sa.ForeignKey('users.user.id'),
            nullable=True,
        ),
        schema='guidebook',
    )


def downgrade():
    op.drop_column('link_checks', 'archive_reviewed_by', schema='guidebook')
    for name, _ in reversed(COLUMNS):
        op.drop_column('link_checks', name, schema='guidebook')
