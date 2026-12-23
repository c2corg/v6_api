"""Add the index of the document changes in some languages.

GET /documents/changes?l=... lists the latest versions of the locales in some
languages. Without an index on the language, PostgreSQL walks
documents_versions back by history_metadata_id until it finds a page of them:
the whole table for a language with few changes.

The index is built with CONCURRENTLY, outside the migration transaction, so
the table stays writable meanwhile. A build that fails leaves an invalid
index: it is dropped and built again when the migration is run again.

Revision ID: c4e9a2f7b1d3
Revises: 8e1f3a5c7b92
Create Date: 2026-12-22 18:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'c4e9a2f7b1d3'
down_revision = '8e1f3a5c7b92'
branch_labels = None
depends_on = None

SCHEMA = 'guidebook'
NAME = 'ix_guidebook_documents_versions_lang_history_metadata_id'


def upgrade():
    # CONCURRENTLY cannot run in a transaction
    with op.get_context().autocommit_block():
        invalid = (
            op.get_bind()
            .execute(
                sa.text(
                    'SELECT 1 FROM pg_index i '
                    'JOIN pg_class c ON c.oid = i.indexrelid '
                    'JOIN pg_namespace n ON n.oid = c.relnamespace '
                    'WHERE n.nspname = :schema AND c.relname = :name '
                    'AND NOT i.indisvalid'
                ),
                {'schema': SCHEMA, 'name': NAME},
            )
            .scalar()
        )
        if invalid:
            op.execute(f'DROP INDEX CONCURRENTLY {SCHEMA}.{NAME}')
        op.execute(
            f'CREATE INDEX CONCURRENTLY IF NOT EXISTS {NAME} '
            f'ON {SCHEMA}.documents_versions (lang, history_metadata_id)'
        )


def downgrade():
    with op.get_context().autocommit_block():
        op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {SCHEMA}.{NAME}')
