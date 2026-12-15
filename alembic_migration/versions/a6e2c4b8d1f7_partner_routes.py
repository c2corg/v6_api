"""Partner routes: a table of the routes of the partner sites, and their waypoints.

`partner_routes` has one row per route of a partner site (a skitour.fr topo, a
gulliver.it itinerary...), named by `(source, external_id)`, the id the outings
keep in `partner_outings.routes`: its title, activities, start and the facts the
site gives of it (`facts`, JSONB keyed by the names of the c2c route fields).
`partner_route_waypoints` links a route to the c2c waypoints it leads to (its
summits, its start), as `partner_outing_waypoints` does for the outings.

Expand only: new tables and an index, nothing the previous version uses is
touched. The rows are written by the harvest from now on; the routes the outings
already name are filled once by `scripts/jobs/fill_partner_routes.py`, which is
not run here (the API is deployed alone, `alembic upgrade head` runs while the
previous version still serves).

The revisions of an earlier catalogue of partner routes (`d7a3c9e1f5b2`,
`e5b1d4a8c7f3`, `a3c7e1b9d5f2`) were never released: their ids are not reused.

Revision ID: a6e2c4b8d1f7
Revises: b3f0c6a2d7e1
Create Date: 2026-12-14 12:00:00.000000

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = 'a6e2c4b8d1f7'
down_revision = 'b3f0c6a2d7e1'
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS guidebook.partner_routes (
            id SERIAL PRIMARY KEY,
            source VARCHAR(32) NOT NULL,
            external_id VARCHAR(128) NOT NULL,
            title VARCHAR(300) NOT NULL,
            title_date DATE NOT NULL,
            lang VARCHAR(2),
            url VARCHAR(500),
            activities guidebook.activity_type[] NOT NULL DEFAULT '{}',
            facts JSONB,
            licence VARCHAR(32),
            geom geometry(POINT, 3857),
            geom_quality VARCHAR(16) NOT NULL DEFAULT 'none',
            area_ids INTEGER[] NOT NULL DEFAULT '{}',
            first_seen_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            last_seen_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            facts_fetched_at TIMESTAMP WITH TIME ZONE,
            CONSTRAINT uq_partner_routes_source_external_id
                UNIQUE (source, external_id),
            CONSTRAINT partner_routes_geom_quality_check
                CHECK (geom_quality IN ('summit', 'start', 'route', 'summit_match',
                                        'area_centroid', 'none'))
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS guidebook.partner_route_waypoints (
            route_id INTEGER NOT NULL
                REFERENCES guidebook.partner_routes (id) ON DELETE CASCADE,
            document_id INTEGER NOT NULL
                REFERENCES guidebook.documents (document_id) ON DELETE CASCADE,
            role VARCHAR(16) NOT NULL,
            position SMALLINT NOT NULL DEFAULT 0,
            method VARCHAR(16) NOT NULL,
            score REAL,
            matched_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            PRIMARY KEY (route_id, document_id, role),
            CONSTRAINT partner_route_waypoints_role_check
                CHECK (role IN ('summit', 'start', 'end', 'hut')),
            CONSTRAINT partner_route_waypoints_method_check
                CHECK (method IN ('manual', 'name', 'geom', 'name_geom', 'outing'))
        )
        """
    )
    op.execute(
        'CREATE INDEX IF NOT EXISTS partner_route_waypoints_document_id_idx '
        'ON guidebook.partner_route_waypoints (document_id)'
    )
    # the outings of a route: `routes @> '[{"id": ...}]'`
    op.execute(
        'CREATE INDEX IF NOT EXISTS partner_outings_routes_idx '
        'ON guidebook.partner_outings USING gin (routes jsonb_path_ops)'
    )


def downgrade():
    op.execute('DROP INDEX IF EXISTS guidebook.partner_outings_routes_idx')
    op.execute('DROP TABLE IF EXISTS guidebook.partner_route_waypoints')
    op.execute('DROP TABLE IF EXISTS guidebook.partner_routes')
