"""Link suggestions: what a moderator's decision needs to be undone.

link_suggestion_decisions.restore: the suggestion as it was, and the link an
apply wrote. The decisions before have none: they are not undone. See
docs/link-suggestions.md.

Revision ID: e5b2d8f1a4c6
Revises: d7a3e9b2c5f1
Create Date: 2026-12-20 08:00:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = 'e5b2d8f1a4c6'
down_revision = 'd7a3e9b2c5f1'
branch_labels = None
depends_on = None


def upgrade():
    # nullable, no default: instant, whatever the size of the table
    op.add_column(
        'link_suggestion_decisions',
        sa.Column('restore', postgresql.JSONB(), nullable=True),
        schema='guidebook',
    )


def downgrade():
    op.drop_column('link_suggestion_decisions', 'restore', schema='guidebook')
