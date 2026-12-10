"""Tell the users added to an xreport too: rename the outing notifications.

Revision ID: b2e6d9f4a7c1
Revises: f8c2a6d4e1b9
Create Date: 2026-12-06 12:00:00.000000

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = 'b2e6d9f4a7c1'
down_revision = 'f8c2a6d4e1b9'
branch_labels = None
depends_on = None

OLD_TABLE = 'outing_participant_notifications'
NEW_TABLE = 'participant_notifications'


def _rename(old_table, new_table, old_column, new_column):
    # the rows waiting are kept: renaming changes only the names
    op.rename_table(old_table, new_table, schema='guidebook')
    op.alter_column(
        new_table, old_column, new_column_name=new_column, schema='guidebook'
    )
    for old, new in (
        (f'{old_table}_{old_column}', f'{new_table}_{new_column}'),
        (f'{old_table}_due_at', f'{new_table}_due_at'),
    ):
        op.execute(
            f'ALTER INDEX guidebook.ix_guidebook_{old} RENAME TO ix_guidebook_{new}'
        )
    for old, new in (
        (f'{old_table}_pkey', f'{new_table}_pkey'),
        (f'{old_table}_user_id_fkey', f'{new_table}_user_id_fkey'),
        (f'{old_table}_{old_column}_fkey', f'{new_table}_{new_column}_fkey'),
        (f'{old_table}_added_by_fkey', f'{new_table}_added_by_fkey'),
    ):
        op.execute(
            f'ALTER TABLE guidebook.{new_table} RENAME CONSTRAINT {old} TO {new}'
        )
    op.execute(
        f'ALTER SEQUENCE guidebook.{old_table}_id_seq RENAME TO {new_table}_id_seq'
    )


def upgrade():
    _rename(OLD_TABLE, NEW_TABLE, 'outing_id', 'document_id')


def downgrade():
    _rename(NEW_TABLE, OLD_TABLE, 'document_id', 'outing_id')
