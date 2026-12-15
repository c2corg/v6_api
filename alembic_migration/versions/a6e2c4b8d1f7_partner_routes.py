"""Partner routes: a table of the routes of the partner sites, and their waypoints.

`partner_routes` has one row per route of a partner site (a skitour.fr topo, a
gulliver.it itinerary...), named by `(source, external_id)`, the id the outings
keep in `partner_outings.routes`: its title, activities, start and the facts the
site gives of it (`facts`, JSONB keyed by the names of the c2c route fields), and
what the outings that followed it alone say (`outing_facts`, dated).
`partner_route_waypoints` links a route to the c2c waypoints it leads to (its
summits, its start), as `partner_outing_waypoints` does for the outings.

Expand only: new tables and an index, nothing the previous version uses is
touched. The index on `partner_outings.routes` is built CONCURRENTLY, outside the
migration transaction, so the harvest keeps writing meanwhile (a build that
fails leaves an invalid index: it is dropped and built again). The rows are written by the harvest from now on; the routes the outings
already name are filled once by `scripts/jobs/fill_partner_routes.py`, which is
not run here (the API is deployed alone, `alembic upgrade head` runs while the
previous version still serves).

The revisions of an earlier catalogue of partner routes (`d7a3c9e1f5b2`,
`e5b1d4a8c7f3`, `a3c7e1b9d5f2`) were never released: their ids are not reused.

Revision ID: a6e2c4b8d1f7
Revises: b3f0c6a2d7e1
Create Date: 2026-12-14 12:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = 'a6e2c4b8d1f7'
down_revision = 'b3f0c6a2d7e1'
branch_labels = None
depends_on = None

SCHEMA = 'guidebook'
ROUTES_INDEX = 'partner_outings_routes_idx'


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
            outing_facts JSONB,
            outing_facts_date DATE,
            licence VARCHAR(32),
            geom geometry(POINT, 3857),
            geom_quality VARCHAR(16) NOT NULL DEFAULT 'none',
            geom_date DATE,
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
    # the outings of a route: `routes @> '[{"id": ...}]'`; CONCURRENTLY cannot run
    # in a transaction
    with op.get_context().autocommit_block():
        _drop_if_invalid(ROUTES_INDEX)
        op.execute(
            f'CREATE INDEX CONCURRENTLY IF NOT EXISTS {ROUTES_INDEX} '
            f'ON {SCHEMA}.partner_outings USING gin (routes jsonb_path_ops)'
        )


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


def downgrade():
    with op.get_context().autocommit_block():
        op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS {SCHEMA}.{ROUTES_INDEX}')
    op.execute('DROP TABLE IF EXISTS guidebook.partner_route_waypoints')
    op.execute('DROP TABLE IF EXISTS guidebook.partner_routes')
