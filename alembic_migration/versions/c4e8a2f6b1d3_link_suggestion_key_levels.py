"""Link suggestions: the rules version of each run, the levels of the names.

The job runs a full analysis again when the rules version changes, and
analyses again the texts naming a name whose level the feedback changed
(link_suggestion_key_levels: the levels at the last run). See
docs/link-suggestions.md.

Revision ID: c4e8a2f6b1d3
Revises: 3b9d67ef4e9f
Create Date: 2026-12-17 14:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'c4e8a2f6b1d3'
down_revision = '3b9d67ef4e9f'
branch_labels = None
depends_on = None


def upgrade():
    # none on the runs before: the next run is a full one
    op.add_column(
        'link_suggestion_runs',
        sa.Column('rules_version', sa.Integer(), nullable=True),
        schema='guidebook',
    )
    op.create_table(
        'link_suggestion_key_levels',
        sa.Column('key', sa.String(length=250), nullable=False),
        sa.Column('level', sa.String(length=10), nullable=False),
        sa.PrimaryKeyConstraint('key'),
        schema='guidebook',
    )


def downgrade():
    op.drop_table('link_suggestion_key_levels', schema='guidebook')
    op.drop_column('link_suggestion_runs', 'rules_version', schema='guidebook')
