"""Add the UI preferences of the users, kept for them on all their devices.

`users.user.ui_preferences` (JSONB): {key: {"v": value, "t": when stored}},
read and written by `/users/ui-preferences` (#2694).

Revision ID: d5a9e3b7f2c4
Revises: b8d4f2a6c1e9
Create Date: 2026-12-10 12:00:00.000000

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = 'd5a9e3b7f2c4'
down_revision = 'b8d4f2a6c1e9'
branch_labels = None
depends_on = None


def upgrade():
    # a constant default: PostgreSQL adds the column without rewriting the table
    op.execute(
        'ALTER TABLE users.user ADD COLUMN IF NOT EXISTS '
        "ui_preferences JSONB NOT NULL DEFAULT '{}'::jsonb"
    )


def downgrade():
    op.execute('ALTER TABLE users.user DROP COLUMN IF EXISTS ui_preferences')
