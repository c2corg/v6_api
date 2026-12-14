"""Add the emails to send to the users added to an outing.

Revision ID: a3f7c2e9b14d
Revises: c4e2a9d7b1f3
Create Date: 2026-11-29 12:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'a3f7c2e9b14d'
down_revision = 'c4e2a9d7b1f3'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'outing_participant_notifications',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('outing_id', sa.Integer(), nullable=False),
        sa.Column('added_by', sa.Integer(), nullable=False),
        sa.Column('due_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.user.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(
            ['outing_id'], ['guidebook.documents.document_id'], ondelete='CASCADE'
        ),
        sa.ForeignKeyConstraint(['added_by'], ['users.user.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        schema='guidebook',
    )
    op.create_index(
        op.f('ix_guidebook_outing_participant_notifications_outing_id'),
        'outing_participant_notifications',
        ['outing_id'],
        unique=False,
        schema='guidebook',
    )
    op.create_index(
        op.f('ix_guidebook_outing_participant_notifications_due_at'),
        'outing_participant_notifications',
        ['due_at'],
        unique=False,
        schema='guidebook',
    )


def downgrade():
    op.drop_index(
        op.f('ix_guidebook_outing_participant_notifications_due_at'),
        table_name='outing_participant_notifications',
        schema='guidebook',
    )
    op.drop_index(
        op.f('ix_guidebook_outing_participant_notifications_outing_id'),
        table_name='outing_participant_notifications',
        schema='guidebook',
    )
    op.drop_table('outing_participant_notifications', schema='guidebook')
