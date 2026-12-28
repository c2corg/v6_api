"""Add the indexes of frequent queries, drop a redundant one.

Found in the prod statistics and slow-query log (issue #2635): each of these
queries reads its whole table today.

- feed_document_changes (user_ids, GIN): the profile feed;
- feed_document_changes (document_id): the feed entry of a document, on every
  create and update;
- feed_followed_users (follower_user_id): the users someone follows (the
  primary key starts with followed_user_id);
- outings (date_end DESC, document_id DESC): the outings list without filter;
- waypoints_stopareas (waypoint_id): the stops of a route's waypoints;
- images (filename) and images_archives (filename): the duplicate filename
  check, on every image created or updated.

favourites (user_id) is dropped: the primary key (user_id, document_id) serves
the same lookups.

The indexes are built with CONCURRENTLY, outside the migration transaction, so
the tables stay writable meanwhile. A build that fails leaves an invalid index:
it is dropped and built again when the migration is run again.

Revision ID: 0120dc9651e2
Revises: e6b2d8f4a1c7
Create Date: 2026-12-11 17:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '0120dc9651e2'
down_revision = 'e6b2d8f4a1c7'
branch_labels = None
depends_on = None

SCHEMA = 'guidebook'

# (index name, table, column list as in CREATE INDEX)
INDEXES = (
    (
        'ix_guidebook_feed_document_changes_user_ids',
        'feed_document_changes',
        'USING gin (user_ids)',
    ),
    (
        'ix_guidebook_feed_document_changes_document_id',
        'feed_document_changes',
        '(document_id)',
    ),
    (
        'ix_guidebook_feed_followed_users_follower_user_id',
        'feed_followed_users',
        '(follower_user_id)',
    ),
    (
        'ix_guidebook_outings_date_end_document_id',
        'outings',
        '(date_end DESC, document_id DESC)',
    ),
    (
        'ix_guidebook_waypoints_stopareas_waypoint_id',
        'waypoints_stopareas',
        '(waypoint_id)',
    ),
    ('ix_guidebook_images_filename', 'images', '(filename)'),
    ('ix_guidebook_images_archives_filename', 'images_archives', '(filename)'),
)

REDUNDANT_INDEX = ('ix_guidebook_favourites_user_id', 'favourites', '(user_id)')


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


def _create(name, table, columns):
    """Build an index without blocking the writes to its table."""
    _drop_if_invalid(name)
    op.execute(
        f'CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {SCHEMA}.{table} {columns}'
    )


def upgrade():
    # CONCURRENTLY cannot run in a transaction
    with op.get_context().autocommit_block():
        for name, table, columns in INDEXES:
            _create(name, table, columns)
        op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {SCHEMA}.{REDUNDANT_INDEX[0]}')


def downgrade():
    with op.get_context().autocommit_block():
        _create(*REDUNDANT_INDEX)
        for name, _table, _columns in reversed(INDEXES):
            op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {SCHEMA}.{name}')
