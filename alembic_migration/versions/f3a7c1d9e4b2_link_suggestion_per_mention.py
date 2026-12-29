"""Link suggestions: one per mention of a document, no more duplicate to remove.

link_suggestions.linked: its document is linked already in the text;
link_suggestions.main: the mention to link if its document is linked once. The
suggestions stored are the main ones of documents not linked (the defaults); the
others are found by the full run of the new rules (RULES_VERSION). See
docs/link-suggestions.md.

The column `mentions` is not used any more. It stays for the previous version,
which serves during the migration: to be dropped by a later one.

Revision ID: f3a7c1d9e4b2
Revises: b7e1f4a8c3d2
Create Date: 2026-12-29 08:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'f3a7c1d9e4b2'
down_revision = 'b7e1f4a8c3d2'
branch_labels = None
depends_on = None

TABLE = 'link_suggestions'
UNIQUE = 'uq_link_suggestions_locale_action_target'
INDEX = 'ix_guidebook_link_suggestions_document_id_lang'


def upgrade():
    op.add_column(
        TABLE,
        sa.Column('linked', sa.Boolean(), nullable=False, server_default='false'),
        schema='guidebook',
    )
    op.add_column(
        TABLE,
        sa.Column('main', sa.Boolean(), nullable=False, server_default='true'),
        schema='guidebook',
    )
    op.create_index(INDEX, TABLE, ['document_id', 'lang'], schema='guidebook')
    op.drop_constraint(UNIQUE, TABLE, schema='guidebook')
    op.execute("DELETE FROM guidebook.link_suggestions WHERE action = 'remove'")


def downgrade():
    # one per document again: the full run of the former rules finds the others
    op.execute(
        'DELETE FROM guidebook.link_suggestions '
        "WHERE linked OR NOT main OR action = 'retarget'"
    )
    op.create_unique_constraint(
        UNIQUE,
        TABLE,
        ['document_id', 'lang', 'action', 'target_id'],
        schema='guidebook',
    )
    op.drop_index(INDEX, TABLE, schema='guidebook')
    op.drop_column(TABLE, 'main', schema='guidebook')
    op.drop_column(TABLE, 'linked', schema='guidebook')
