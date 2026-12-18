"""The videos of other sites linked by the texts (see c2corg_api.linkcheck.video)."""

from sqlalchemy.sql.schema import Column, Index
from sqlalchemy.sql.sqltypes import DateTime, Float, Integer, SmallInteger, String, Text

from c2corg_api.models import Base, schema

# the status of a video: never asked yet, there (its title, author... known),
# not there any more (removed, or never was), there but not to be played here
# (private, or its author refuses the players of other sites: the link stays,
# without player nor thumbnail)
UNCHECKED = 'unchecked'
OK = 'ok'
GONE = 'gone'
RESTRICTED = 'restricted'


class VideoCheck(Base):
    """A video of YouTube, Vimeo or Dailymotion that a text links or embeds."""

    # One row per video, whatever the addresses written for it (youtu.be/x,
    # youtube.com/watch?v=x&si=...). Created when a text links it, deleted
    # some time after no text does any more (last_seen_at). What the site of
    # the video says of it (title, author, thumbnail, duration) is asked again
    # within 30 days and dropped when it cannot be: the rule of YouTube for
    # the data of its API kept by other sites.

    __tablename__ = 'video_checks'

    # youtube, vimeo, dailymotion (linkcheck.video.PROVIDERS)
    provider = Column(String(20), primary_key=True)

    # the id of the video on its site; for Vimeo, with the hash of an unlisted
    # video (123456/abcdef): it does not play without it
    video_id = Column(String(100), primary_key=True)

    status = Column(String(20), nullable=False, default=UNCHECKED)

    # the HTTP status of the last answer of the site, or the kind of error
    # (timeout, dns...: see linkcheck.fetch)
    http_status = Column(SmallInteger)
    error = Column(String(30))

    # as the site gives them (ok only)
    title = Column(String(300))
    author_name = Column(String(300))
    author_url = Column(Text)
    thumbnail_url = Column(Text)
    # in seconds; not given by YouTube
    duration = Column(Integer)
    # its width / its height (0.5625: vertical, 9:16), for the box of the
    # thumbnail and of the player; not given by YouTube (its oEmbed gives a
    # vertical video the shape of a landscape one)
    aspect_ratio = Column(Float)

    checked_at = Column(DateTime(timezone=True))
    next_check_at = Column(DateTime(timezone=True))

    # last time a text linked it
    last_seen_at = Column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        Index('ix_guidebook_video_checks_next_check_at', 'next_check_at'),
        {'schema': schema},
    )
