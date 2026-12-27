from contextlib import contextmanager

from sqlalchemy.orm import (
    declarative_base,
    scoped_session,
    sessionmaker,
)

schema = 'guidebook'
users_schema = 'users'

DBSession = scoped_session(sessionmaker())


@contextmanager
def commit_or_rollback(session):
    """Commit what the block does, or roll it back if it raises."""
    # as `with transaction.manager:` did, for the scripts
    try:
        yield session
    except BaseException:
        session.rollback()
        raise
    session.commit()


class BaseMixin:
    __table_args__ = {'schema': schema}


Base = declarative_base(cls=BaseMixin)


# all models, for which tables should be created, must be listed here:
from c2corg_api.models import document  # noqa
from c2corg_api.models import coverage  # noqa
from c2corg_api.models import waypoint  # noqa
from c2corg_api.models import route  # noqa
from c2corg_api.models import document_history  # noqa
from c2corg_api.models import document_topic  # noqa
from c2corg_api.models import favourite  # noqa
from c2corg_api.models import image  # noqa
from c2corg_api.models import user  # noqa
from c2corg_api.models import association  # noqa
from c2corg_api.models import topo_map  # noqa
from c2corg_api.models import area  # noqa
from c2corg_api.models import area_association  # noqa
from c2corg_api.models import topo_map_association  # noqa
from c2corg_api.models import user_profile  # noqa
from c2corg_api.models import outing  # noqa
from c2corg_api.models import es_sync  # noqa
from c2corg_api.models import association_views  # noqa
from c2corg_api.models import cache_version  # noqa
from c2corg_api.models import xreport  # noqa
from c2corg_api.models import article  # noqa
from c2corg_api.models import book  # noqa
from c2corg_api.models import feed  # noqa
from c2corg_api.models import account_removal  # noqa
from c2corg_api.models import deleted_document  # noqa
from c2corg_api.models import document_link  # noqa
from c2corg_api.models import external_link  # noqa
from c2corg_api.models import link_check  # noqa
from c2corg_api.models import video_check  # noqa
from c2corg_api.models import merged_document  # noqa
from c2corg_api.models import image_embed  # noqa
from c2corg_api.models import image_duplicate  # noqa
from c2corg_api.models import missing_access  # noqa
from c2corg_api.models import harvest  # noqa
from c2corg_api.models import avalanche_bulletin  # noqa
from c2corg_api.models import avalanche_region  # noqa
from c2corg_api.models import region_weather  # noqa
from c2corg_api.models import partner_outing  # noqa
from c2corg_api.models import participant_notification  # noqa
from c2corg_api.models import link_suggestion  # noqa
from c2corg_api.models import waypoint_restriction  # noqa
from c2corg_api.models import airspace  # noqa
from c2corg_api.models import weather_station  # noqa

document_types = {
    xreport.XREPORT_TYPE: xreport.Xreport,
    article.ARTICLE_TYPE: article.Article,
    waypoint.WAYPOINT_TYPE: waypoint.Waypoint,
    book.BOOK_TYPE: book.Book,
    route.ROUTE_TYPE: route.Route,
    image.IMAGE_TYPE: image.Image,
    user_profile.USERPROFILE_TYPE: user_profile.UserProfile,
    topo_map.MAP_TYPE: topo_map.TopoMap,
    area.AREA_TYPE: area.Area,
    outing.OUTING_TYPE: outing.Outing,
}

document_locale_types = {
    xreport.XREPORT_TYPE: xreport.XreportLocale,
    article.ARTICLE_TYPE: document.DocumentLocale,
    waypoint.WAYPOINT_TYPE: waypoint.WaypointLocale,
    book.BOOK_TYPE: document.DocumentLocale,
    route.ROUTE_TYPE: route.RouteLocale,
    image.IMAGE_TYPE: document.DocumentLocale,
    user_profile.USERPROFILE_TYPE: document.DocumentLocale,
    topo_map.MAP_TYPE: document.DocumentLocale,
    area.AREA_TYPE: document.DocumentLocale,
    outing.OUTING_TYPE: outing.OutingLocale,
}
