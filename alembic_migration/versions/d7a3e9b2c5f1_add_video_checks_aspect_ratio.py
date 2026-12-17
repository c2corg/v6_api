"""Add the shape of the videos of other sites (video_checks.aspect_ratio).

Filled by the video checker: the videos of Vimeo and Dailymotion that play
are asked again at its next runs (about 600 videos, 20 every 10 minutes);
YouTube gives no shape.

Revision ID: d7a3e9b2c5f1
Revises: c4e8a2f6b1d3
Create Date: 2026-12-17 18:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'd7a3e9b2c5f1'
down_revision = 'c4e8a2f6b1d3'
branch_labels = None
depends_on = None


def upgrade():
    # nullable, no default: instant, whatever the size of the table
    op.add_column(
        'video_checks',
        sa.Column('aspect_ratio', sa.Float(), nullable=True),
        schema='guidebook',
    )
    op.execute(
        'update guidebook.video_checks set next_check_at = now() '
        "where status = 'ok' and provider in ('vimeo', 'dailymotion')"
    )


def downgrade():
    op.drop_column('video_checks', 'aspect_ratio', schema='guidebook')
