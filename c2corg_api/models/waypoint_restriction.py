from sqlalchemy import Column, DateTime, ForeignKey, Integer, Text

from c2corg_api.models import Base, schema


class WaypointRestriction(Base):
    """What an official source says of the use of a waypoint, today (#2806).

    Harvested (c2corg_api.waypoint_restrictions), never edited: outside the
    wiki tables and their archives, as the partner outings. One row by
    waypoint and source: the FFVL open data ('ffvl') for the paragliding
    take-offs and landings whose `url` is the page of an FFVL site. Written
    only when something changed, the cache version of the waypoint moved with
    it; deleted with the waypoint, or when its `url` no longer leads to a site
    of the source.
    """

    __tablename__ = 'waypoint_restrictions'

    waypoint_id = Column(
        Integer,
        ForeignKey(schema + '.waypoints.document_id', ondelete='CASCADE'),
        primary_key=True,
    )
    source = Column(Text, primary_key=True)
    # the id of the site in the source (the FFVL `suid`)
    source_ref = Column(Text, nullable=False)
    # as the source says it: 'actif', 'interdit', 'non_praticable_temporaire'...
    status = Column(Text)
    # the texts of the source, as published (French for the FFVL)
    restrictions = Column(Text)
    warnings = Column(Text)
    # a temporary alert (works, helicopters...)
    alert = Column(Text)
    # when the source last changed the site, when the row was last written
    source_updated_at = Column(DateTime(timezone=True))
    fetched_at = Column(DateTime(timezone=True), nullable=False)

    __table_args__ = ({'schema': schema},)
