"""Partner outings: the routes and the c2c waypoints they pass by.

`partner_outings.routes` (JSONB) is the list of the routes (itineraries, topos)
of the partner site that the outing followed: the same few values repeated on
the outings of a route cost nothing, and a `partner_routes` catalogue can later
be built from them. `partner_outing_waypoints` links a partner outing to the c2c
waypoints it goes through (its summits, its start): the partner gives the places
(skitour.fr) or the job guesses them from the hints of the outing, and
`GET /partner-outings` filters on them (`w`, `for_waypoint`, `for_route`).

An earlier design of this feature (tables `partner_routes`, `partner_outing_routes`
and `partner_route_documents`, three revisions) was never released, so nothing
drops them: a development database that ran them needs `alembic stamp
c4e8a2f6d1b3` before `alembic upgrade head`, and can drop those tables by hand.

Revision ID: b8d4f2a6c1e9
Revises: c4e8a2f6d1b3
Create Date: 2026-12-09 09:00:00.000000

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = 'b8d4f2a6c1e9'
down_revision = 'c4e8a2f6d1b3'
branch_labels = None
depends_on = None


def upgrade():
    # NULL: not known (not read); '[]': read, none; else
    # [{"id": "<route id on the site>", "title": "...", "url": "..."}], main first
    op.execute(
        'ALTER TABLE guidebook.partner_outings ADD COLUMN IF NOT EXISTS routes JSONB'
    )
    # `end` and `hut` have no producer yet
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS guidebook.partner_outing_waypoints (
            outing_id INTEGER NOT NULL
                REFERENCES guidebook.partner_outings (id) ON DELETE CASCADE,
            document_id INTEGER NOT NULL
                REFERENCES guidebook.documents (document_id) ON DELETE CASCADE,
            role VARCHAR(16) NOT NULL,
            position SMALLINT NOT NULL DEFAULT 0,
            method VARCHAR(16) NOT NULL,
            score REAL,
            matched_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            PRIMARY KEY (outing_id, document_id, role),
            CONSTRAINT partner_outing_waypoints_role_check
                CHECK (role IN ('summit', 'start', 'end', 'hut')),
            CONSTRAINT partner_outing_waypoints_method_check
                CHECK (method IN ('manual', 'name', 'geom', 'name_geom'))
        )
        """
    )
    op.execute(
        'CREATE INDEX IF NOT EXISTS partner_outing_waypoints_document_id_idx '
        'ON guidebook.partner_outing_waypoints (document_id)'
    )


def downgrade():
    op.execute('DROP TABLE IF EXISTS guidebook.partner_outing_waypoints')
    op.execute('ALTER TABLE guidebook.partner_outings DROP COLUMN IF EXISTS routes')
