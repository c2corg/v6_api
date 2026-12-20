"""Index the geometry of the partner tracks.

For the tracks of the partner outings in the outings overlay of the map
(`GET /outings/map/tracks?partners=1`), which read the tracks in a box.

Revision ID: a9c4e7f2b6d1
Revises: d7a3e9b2c5f1
Create Date: 2026-12-20 10:00:00.000000

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = 'a9c4e7f2b6d1'
down_revision = 'd7a3e9b2c5f1'
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        'CREATE INDEX partner_tracks_geom_idx '
        'ON guidebook.partner_tracks USING gist (geom)'
    )


def downgrade():
    op.execute('DROP INDEX guidebook.partner_tracks_geom_idx')
