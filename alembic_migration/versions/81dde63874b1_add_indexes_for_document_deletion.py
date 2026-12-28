"""Add the indexes that deleting a document needs.

Deleting a document deletes its archive rows. Each deleted archive row is checked
against the foreign keys of documents_versions, which have no index: a full scan
of the table (3.4M rows on prod) per row, so a few seconds per document. The
archives and the favourites log are looked up by document the same way. Seen on
prod (issue #2635): 240 deletions a day at 130-350 ms per statement, and the
largest share of the rows read by sequential scans.

- documents_versions (document_archive_id), (document_locales_archive_id) and
  (document_geometry_archive_id): the foreign key checks;
- documents_archives (document_id) and documents_geometries_archives
  (document_id): their unique index starts with version;
- favourites_log (document_id) and (user_id): declared in the model, never
  created.

Built with CONCURRENTLY, as in 0120dc9651e2. About 75 MB per index on
documents_versions.

Revision ID: 81dde63874b1
Revises: 0120dc9651e2
Create Date: 2026-12-11 17:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '81dde63874b1'
down_revision = '0120dc9651e2'
branch_labels = None
depends_on = None

SCHEMA = 'guidebook'

# (index name, table, column)
INDEXES = (
    (
        'ix_guidebook_documents_versions_document_archive_id',
        'documents_versions',
        'document_archive_id',
    ),
    (
        'ix_guidebook_documents_versions_document_locales_archive_id',
        'documents_versions',
        'document_locales_archive_id',
    ),
    (
        'ix_guidebook_documents_versions_document_geometry_archive_id',
        'documents_versions',
        'document_geometry_archive_id',
    ),
    (
        'ix_guidebook_documents_archives_document_id',
        'documents_archives',
        'document_id',
    ),
    (
        'ix_guidebook_documents_geometries_archives_document_id',
        'documents_geometries_archives',
        'document_id',
    ),
    ('ix_guidebook_favourites_log_document_id', 'favourites_log', 'document_id'),
    ('ix_guidebook_favourites_log_user_id', 'favourites_log', 'user_id'),
)


def _drop_if_invalid(name):
    """Drop an index left invalid by a concurrent build that failed."""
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
            {'schema': SCHEMA, 'name': name},
        )
        .scalar()
    )
    if invalid:
        op.execute(f'DROP INDEX CONCURRENTLY {SCHEMA}.{name}')


def upgrade():
    # CONCURRENTLY cannot run in a transaction
    with op.get_context().autocommit_block():
        for name, table, column in INDEXES:
            _drop_if_invalid(name)
            op.execute(
                f'CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} '
                f'ON {SCHEMA}.{table} ({column})'
            )


def downgrade():
    with op.get_context().autocommit_block():
        for name, _table, _column in reversed(INDEXES):
            op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {SCHEMA}.{name}')
