"""Add the checks of the videos of other sites linked by the texts.

Revision ID: 3b9d67ef4e9f
Revises: 2927c58d42cd
Create Date: 2026-12-16 16:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '3b9d67ef4e9f'
down_revision = '2927c58d42cd'
branch_labels = None
depends_on = None


def upgrade():
    # a new table, empty: the video checker fills it from the links of the
    # texts at its first run
    op.create_table(
        'video_checks',
        sa.Column('provider', sa.String(length=20), nullable=False),
        sa.Column('video_id', sa.String(length=100), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('http_status', sa.SmallInteger(), nullable=True),
        sa.Column('error', sa.String(length=30), nullable=True),
        sa.Column('title', sa.String(length=300), nullable=True),
        sa.Column('author_name', sa.String(length=300), nullable=True),
        sa.Column('author_url', sa.Text(), nullable=True),
        sa.Column('thumbnail_url', sa.Text(), nullable=True),
        sa.Column('duration', sa.Integer(), nullable=True),
        sa.Column('checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('next_check_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('provider', 'video_id'),
        schema='guidebook',
    )
    op.create_index(
        'ix_guidebook_video_checks_next_check_at',
        'video_checks',
        ['next_check_at'],
        unique=False,
        schema='guidebook',
    )


def downgrade():
    op.drop_index(
        'ix_guidebook_video_checks_next_check_at',
        table_name='video_checks',
        schema='guidebook',
    )
    op.drop_table('video_checks', schema='guidebook')
