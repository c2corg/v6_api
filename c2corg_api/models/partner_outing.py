from geoalchemy2 import Geometry
from sqlalchemy import (
    ARRAY,
    REAL,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import declared_attr

from c2corg_api.models import Base, enums, schema
from c2corg_api.models.utils import ArrayOfEnum

# how precisely the position of a partner outing is known: given by the partner
# (`summit`, `start`, `route`), or found by the job from the hints of an outing
# without coordinates (`summit_match`: a c2c summit of the same name;
# `area_centroid`: the centroid of its region), or unknown (`none`)
GEOM_QUALITIES = (
    'summit',
    'start',
    'route',
    'summit_match',
    'area_centroid',
    'none',
)
# health of a source, see the job harvesting the partner outings
SOURCE_STATUSES = (
    'never_run',
    'ok',
    'degraded',
    'blocked',
    'down',
    'failing',
    'disabled',
)


# the part a c2c waypoint plays in a partner outing (`partner_outing_waypoints`):
# `end` and `hut` have no producer yet (a topo-guide route could give them)
WAYPOINT_ROLES = ('summit', 'start', 'end', 'hut')
# how a link was found: by hand, by the name (and altitude) of the summit, by
# the position only, or by both (see jobs/partner_waypoints.py)
WAYPOINT_METHODS = ('manual', 'name', 'geom', 'name_geom')
# a route has one more: the link is the one of the outings that followed it alone
ROUTE_WAYPOINT_METHODS = (*WAYPOINT_METHODS, 'outing')


def _in_list(column, values):
    return '{} IN ({})'.format(column, ', '.join(f"'{v}'" for v in values))


class PartnerOuting(Base):
    """An outing reported on a partner site (skitour.fr, gulliver.it...).

    Harvested by the partner outings job, shown next to the outings of the
    topoguide. Not a document: no history, no locale, no association. Only
    the fields needed to list and link the report are kept.
    """

    __tablename__ = 'partner_outings'
    __table_args__ = (
        UniqueConstraint(
            'source', 'external_id', name='uq_partner_outings_source_external_id'
        ),
        CheckConstraint(
            _in_list('geom_quality', GEOM_QUALITIES),
            name='partner_outings_geom_quality_check',
        ),
        Index('partner_outings_date_idx', text('date DESC')),
        Index('partner_outings_geom_idx', 'geom', postgresql_using='gist'),
        Index('partner_outings_area_ids_idx', 'area_ids', postgresql_using='gin'),
        # the outings of a partner route: `routes @> '[{"id": ...}]'`
        Index(
            'partner_outings_routes_idx',
            'routes',
            postgresql_using='gin',
            postgresql_ops={'routes': 'jsonb_path_ops'},
        ),
        {'schema': schema},
    )

    id = Column(Integer, primary_key=True)
    # 'skitour', 'gulliver'... validated in code, not an enum
    source = Column(String(32), nullable=False)
    external_id = Column(String(64), nullable=False)
    # the report page on the partner site
    url = Column(String(500), nullable=False)
    title = Column(String(300), nullable=False)
    lang = Column(String(2))
    # the day of the outing, in the local time of the source
    date = Column(Date, nullable=False)
    author = Column(String(100))
    author_url = Column(String(500))
    # the region as the partner writes it
    region = Column(String(200))
    activities = Column(ArrayOfEnum(enums.activity_type), nullable=False)
    # the raw activity code of the partner: 'skimo', 'skisteep'...
    source_activity = Column(String(32))
    ski_rating_min = Column(enums.ski_rating)
    ski_rating_max = Column(enums.ski_rating)
    # the raw rating ('3.2', 'BSA'...) and its system ('c2c_ski', 'blachere')
    rating_raw = Column(String(32))
    rating_system = Column(String(16))
    steep = Column(Boolean, nullable=False, default=False, server_default=text('false'))
    elevation_max = Column(SmallInteger)
    height_diff_up = Column(SmallInteger)
    orientations = Column(ArrayOfEnum(enums.orientation_type))
    # small structured figures only
    snow = Column(JSONB)
    # the public GPX file of the report on the partner site; the tracks phase
    # of the job fetches it and stores its points in partner_tracks
    gpx_url = Column(String(500))
    # the free texts of the report, plain text keyed by kind ('narrative',
    # 'conditions', 'access'...: see HarvestedOuting.texts). Stored, NEVER
    # served by the API (the partners' licences forbid republishing them).
    texts = Column(JSONB)
    # The routes (itineraries, topos) the outing followed, the main one first:
    # [{"id": "<the id of the route on the site, or a key made of its names>",
    # "title": "...", "url": "..."}] (see HarvestedRoute). NULL: not known (the
    # run did not read them: the stored value is kept); [] : read, none. The
    # outing only names its routes: their data is in `partner_routes`, by
    # `(source, id)`.
    routes = Column(JSONB)
    geom = Column(Geometry(geometry_type='POINT', srid=3857, spatial_index=False))
    geom_quality = Column(
        String(16), nullable=False, default='none', server_default='none'
    )
    # the areas (all types) containing geom
    area_ids = Column(
        ARRAY(Integer),
        nullable=False,
        default=list,
        server_default=text("'{}'"),
    )
    first_seen_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    fetched_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class _WaypointLink:
    """The columns of a link to a c2c waypoint (the tables are `partner_*_waypoints`).

    Found by the jobs (jobs/partner_waypoints.py), who replace the links of an
    owner each time they read its places, except the `manual` ones, which nothing
    touches. `position`: the order among the places of the same role (skitour.fr
    lists several summits). `score`: the distance in metres (`geom`,
    `name_geom`), none for a name alone.
    """

    @declared_attr
    def document_id(self):
        return Column(
            Integer,
            ForeignKey(f'{schema}.documents.document_id', ondelete='CASCADE'),
            nullable=False,
        )

    role = Column(String(16), nullable=False)
    position = Column(SmallInteger, nullable=False, default=0, server_default=text('0'))
    method = Column(String(16), nullable=False)
    score = Column(REAL)
    matched_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


def _link_constraints(table, owner, methods):
    return (
        PrimaryKeyConstraint(owner, 'document_id', 'role'),
        CheckConstraint(_in_list('role', WAYPOINT_ROLES), name=f'{table}_role_check'),
        CheckConstraint(_in_list('method', methods), name=f'{table}_method_check'),
        Index(f'{table}_document_id_idx', 'document_id'),
        {'schema': schema},
    )


class PartnerOutingWaypoint(_WaypointLink, Base):
    """A c2c waypoint a partner outing passes by: its summit, its start."""

    __tablename__ = 'partner_outing_waypoints'
    __table_args__ = _link_constraints(__tablename__, 'outing_id', WAYPOINT_METHODS)

    outing_id = Column(
        Integer,
        ForeignKey(f'{schema}.partner_outings.id', ondelete='CASCADE'),
        nullable=False,
    )


class PartnerRoute(Base):
    """A route of a partner site (a skitour.fr topo, a gulliver.it itinerary...).

    One row per `(source, external_id)`, the id the outings name it by
    (`partner_outings.routes[].id`): written by the harvest in the transaction of
    the outings (jobs/partner_routes.py), for the sources that give a route its
    own identity. Not a document: no history, no locale. The row is meant to be
    shown as a c2c route: `facts` is keyed by the names of the columns of
    `models.route.Route`, and `partner_route_waypoints` is its associations.
    The outings of the route are those that name it: its counts and dates are
    derived, never stored.
    """

    __tablename__ = 'partner_routes'
    __table_args__ = (
        UniqueConstraint(
            'source', 'external_id', name='uq_partner_routes_source_external_id'
        ),
        CheckConstraint(
            _in_list('geom_quality', GEOM_QUALITIES),
            name='partner_routes_geom_quality_check',
        ),
        {'schema': schema},
    )

    id = Column(Integer, primary_key=True)
    source = Column(String(32), nullable=False)
    # the id of the site, or a key made of the names (`name:...`, gipfelbuch.ch)
    external_id = Column(String(128), nullable=False)
    # the title of the most recent outing that named the route, and its date
    # (an older outing, backfilled later, does not replace it)
    title = Column(String(300), nullable=False)
    title_date = Column(Date, nullable=False)
    lang = Column(String(2))
    # only for a source whose adapter cannot build it from the id
    url = Column(String(500))
    # the union of the activities of its outings
    activities = Column(
        ArrayOfEnum(enums.activity_type),
        nullable=False,
        default=list,
        server_default=text("'{}'"),
    )
    # What the site says of the route, by the name of the c2c field
    # (`elevation_max`, `height_diff_up`, `orientations`, `ski_rating`,
    # `global_rating`...: partners.normalise.route_facts), plus `ski_rating_min`,
    # `grades_raw` (the scales c2c does not have), `start` and `summits`. A new
    # reading replaces the keys it has and keeps the others.
    facts = Column(JSONB)
    # What the outings that followed the route alone say (their altitude, height
    # difference, orientations, ski rating), for the sites without a route page;
    # the newest outing leads (`outing_facts_date`). Served under `facts`.
    outing_facts = Column(JSONB)
    outing_facts_date = Column(Date)
    # the licence of the facts the site gives ('CC BY-SA 4.0' for a topo guide)
    licence = Column(String(32))
    # where the route is: its start when the site gives it, else the point of
    # its newest outing (`summit`, `start`, `route`)
    geom = Column(Geometry(geometry_type='POINT', srid=3857, spatial_index=False))
    geom_quality = Column(
        String(16), nullable=False, default='none', server_default='none'
    )
    # the date of the outing the point comes from (an older one, backfilled later,
    # does not replace it)
    geom_date = Column(Date)
    # the areas (all types) containing geom
    area_ids = Column(
        ARRAY(Integer), nullable=False, default=list, server_default=text("'{}'")
    )
    first_seen_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_seen_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    facts_fetched_at = Column(DateTime(timezone=True))


class PartnerRouteWaypoint(_WaypointLink, Base):
    """A c2c waypoint a partner route leads to: its summits, its start.

    From the places the site gives of the route (`facts.start`, `facts.summits`),
    and from the links of the outings that followed the route alone (`outing`).
    """

    __tablename__ = 'partner_route_waypoints'
    __table_args__ = _link_constraints(
        __tablename__, 'route_id', ROUTE_WAYPOINT_METHODS
    )

    route_id = Column(
        Integer,
        ForeignKey(f'{schema}.partner_routes.id', ondelete='CASCADE'),
        nullable=False,
    )


# the state of a partner track: read (`ok`), to try again (`failed`: the site
# failed), or not usable (`invalid`: not a GPX, too big, no line; tried again
# only when the outing links to another file)
TRACK_STATUSES = ('ok', 'failed', 'invalid')


class PartnerTrack(Base):
    """The GPX track of a partner outing (its `gpx_url`), points only.

    Fetched after the outings, a few a run (jobs/partner_tracks.py). Only the
    longitude, latitude and elevation of the points are kept: no time, heart
    rate, name or author. Served by `GET /partner-outings/{id}/track`, with
    the credit and licence of the source. Deleted with its outing.
    """

    __tablename__ = 'partner_tracks'
    __table_args__ = (
        UniqueConstraint(
            'source', 'external_id', name='uq_partner_tracks_source_external_id'
        ),
        ForeignKeyConstraint(
            ['source', 'external_id'],
            [
                f'{schema}.partner_outings.source',
                f'{schema}.partner_outings.external_id',
            ],
            name='fk_partner_tracks_outing',
            ondelete='CASCADE',
        ),
        CheckConstraint(
            _in_list('status', TRACK_STATUSES), name='partner_tracks_status_check'
        ),
        # the tracks in the box of the map (`&&`), see views/partner_map_tracks.py
        Index('partner_tracks_geom_idx', 'geom', postgresql_using='gist'),
        {'schema': schema},
    )

    id = Column(Integer, primary_key=True)
    source = Column(String(32), nullable=False)
    external_id = Column(String(64), nullable=False)
    # the file that was read
    gpx_url = Column(String(500), nullable=False)
    status = Column(String(16), nullable=False)
    detail = Column(String(200))
    attempts = Column(Integer, nullable=False, default=0, server_default=text('0'))
    last_attempt_at = Column(DateTime(timezone=True), nullable=False)
    fetched_at = Column(DateTime(timezone=True))
    # a MULTILINESTRING, EPSG:3857 (2D, as the c2c geometries)
    geom = Column(Geometry(geometry_type='GEOMETRY', srid=3857, spatial_index=False))
    point_count = Column(Integer)
    simplified = Column(
        Boolean, nullable=False, default=False, server_default=text('false')
    )


class PartnerSource(Base):
    """The health of a partner source: its last run and its cursor."""

    __tablename__ = 'partner_sources'
    __table_args__ = (
        CheckConstraint(
            _in_list('status', SOURCE_STATUSES),
            name='partner_sources_status_check',
        ),
        {'schema': schema},
    )

    source = Column(String(32), primary_key=True)
    status = Column(
        String(16), nullable=False, default='never_run', server_default='never_run'
    )
    status_detail = Column(String(500))
    last_run_at = Column(DateTime(timezone=True))
    # last run with status ok or degraded
    last_success_at = Column(DateTime(timezone=True))
    last_error_at = Column(DateTime(timezone=True))
    consecutive_failures = Column(
        Integer, nullable=False, default=0, server_default=text('0')
    )
    last_duration_ms = Column(Integer)
    last_requests = Column(Integer)
    # the items returned by the adapter
    last_fetched = Column(Integer)
    last_upserted = Column(Integer)
    # {"unmapped_activity:climb": 4, "parse_error": 1}
    last_skipped = Column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    # owned by the adapter, opaque to the job
    cursor = Column(JSONB)


class PartnerLookup(Base):
    """A durable cache of the secondary fetches of a source (gulliver routes)."""

    __tablename__ = 'partner_lookups'
    __table_args__ = {'schema': schema}

    source = Column(String(32), primary_key=True)
    # 'route:57949'
    key = Column(String(128), primary_key=True)
    # the extracted fields only, never the raw payload
    data = Column(JSONB, nullable=False)
    fetched_at = Column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
