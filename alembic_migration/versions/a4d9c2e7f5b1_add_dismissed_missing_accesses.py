"""Add the routes and huts a moderator told need no access.

Revision ID: a4d9c2e7f5b1
Revises: 9c4e7a2b6d18
Create Date: 2026-12-25 16:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'a4d9c2e7f5b1'
down_revision = '9c4e7a2b6d18'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'dismissed_missing_accesses',
        sa.Column('document_id', sa.Integer(), autoincrement=False, nullable=False),
        sa.Column('reason', sa.String(250), nullable=True),
        sa.Column('dismissed_by', sa.Integer(), nullable=True),
        sa.Column(
            'dismissed_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ['document_id'], ['guidebook.documents.document_id'], ondelete='CASCADE'
        ),
        sa.ForeignKeyConstraint(
            ['dismissed_by'], ['users.user.id'], ondelete='SET NULL'
        ),
        sa.PrimaryKeyConstraint('document_id'),
        schema='guidebook',
    )


def downgrade():
    op.drop_table('dismissed_missing_accesses', schema='guidebook')
