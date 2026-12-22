import datetime
from dataclasses import dataclass

import pytest
from sqlalchemy.sql.expression import any_, exists, or_

from c2corg_api.models.area import Area
from c2corg_api.models.area_association import AreaAssociation
from c2corg_api.models.association import Association, AssociationLog
from c2corg_api.models.document import (
    ArchiveDocument,
    ArchiveDocumentGeometry,
    ArchiveDocumentLocale,
    Document,
    DocumentGeometry,
    DocumentLocale,
)
from c2corg_api.models.document_history import HistoryMetaData
from c2corg_api.models.favourite import Favourite, FavouriteFolder, FavouriteLog
from c2corg_api.models.feed import DocumentChange, update_feed_document_create
from c2corg_api.models.image import Image
from c2corg_api.models.mailinglist import Mailinglist
from c2corg_api.models.outing import OUTING_TYPE, Outing, OutingLocale
from c2corg_api.models.route import ROUTE_TYPE, Route, RouteLocale
from c2corg_api.models.token import Token
from c2corg_api.models.topo_map import TopoMap
from c2corg_api.models.topo_map_association import TopoMapAssociation
from c2corg_api.models.user import User
from c2corg_api.models.user_profile import (
    USERPROFILE_TYPE,
    ArchiveUserProfile,
    UserProfile,
)
from c2corg_api.models.waypoint import WAYPOINT_TYPE, Waypoint, WaypointLocale
from c2corg_api.scripts.users.merge import merge_user_accounts
from c2corg_api.views.document import create_new_version


@dataclass
class Docs:
    """The users to merge and their documents, built by `docs`."""

    contributor: User
    contributor2: User
    map1: TopoMap
    waypoint1: Waypoint
    route1: Route
    outing1: Outing
    outing2: Outing


@pytest.fixture
def docs(session, user_ids) -> Docs:
    contributor = session.get(User, user_ids['contributor'])
    contributor2 = session.get(User, user_ids['contributor2'])

    ml = Mailinglist(
        listname='avalanche',
        user_id=contributor.id,
        email=contributor.email,
    )
    session.add(ml)

    area = Area(
        area_type='range',
        locales=[DocumentLocale(lang='fr', title='Chartreuse')],
        geometry=DocumentGeometry(
            geom_detail='SRID=3857;POLYGON((668518.249382151 5728802.39591739,668518.249382151 5745465.66808356,689156.247019149 5745465.66808356,689156.247019149 5728802.39591739,668518.249382151 5728802.39591739))'  # noqa
        ),
    )
    session.add(area)
    session.add(AreaAssociation(document=contributor.profile, area=area))
    session.flush()

    map1 = TopoMap(
        code='3232ET',
        editor='IGN',
        scale='25000',
        locales=[DocumentLocale(lang='fr', title='Belley')],
        geometry=DocumentGeometry(
            geom_detail='SRID=3857;POLYGON((611774.917032556 5706934.10657514,611774.917032556 5744215.5846397,642834.402570357 5744215.5846397,642834.402570357 5706934.10657514,611774.917032556 5706934.10657514))'  # noqa: E501
        ),
    )
    session.add(map1)
    session.flush()
    session.add(TopoMapAssociation(document=contributor.profile, topo_map=map1))
    session.flush()

    waypoint1 = Waypoint(
        waypoint_type='summit',
        elevation=2203,
        locales=[WaypointLocale(lang='en', title='Mont Granier')],
        geometry=DocumentGeometry(geom='SRID=3857;POINT(635956 5723604)'),
    )
    session.add(waypoint1)
    session.flush()
    create_new_version(waypoint1, contributor.id)
    update_feed_document_create(waypoint1, contributor.id)

    route1_geometry = DocumentGeometry(
        geom_detail='SRID=3857;LINESTRING(635956 5723604, 635966 5723644)',
        geom='SRID=3857;POINT(635961 5723624)',
    )
    route1 = Route(activities=['skitouring'], geometry=route1_geometry)
    route1.locales.append(
        RouteLocale(
            lang='en',
            title='Mont Blanc from the air',
            description='...',
            title_prefix='Mont Blanc :',
            gear='paraglider',
        )
    )
    session.add(route1)
    session.flush()
    create_new_version(route1, contributor.id)
    update_feed_document_create(route1, contributor.id)
    session.add(Association.create(parent_document=waypoint1, child_document=route1))

    outing1 = Outing(
        activities=['skitouring'],
        date_start=datetime.date(2016, 1, 1),
        date_end=datetime.date(2016, 1, 1),
        elevation_max=1500,
        locales=[OutingLocale(lang='en', title='foo')],
        geometry=DocumentGeometry(
            geom_detail='SRID=3857;LINESTRING(635956 5723604, 635966 5723644)'
        ),
    )
    session.add(outing1)
    session.flush()
    create_new_version(outing1, contributor.id)
    update_feed_document_create(outing1, contributor.id)

    outing2 = Outing(
        activities=['skitouring'],
        date_start=datetime.date(2016, 1, 1),
        date_end=datetime.date(2016, 1, 1),
        elevation_max=1500,
        locales=[OutingLocale(lang='en', title='foo')],
        geometry=DocumentGeometry(
            geom_detail='SRID=3857;LINESTRING(635956 5723604, 635966 5723644)'
        ),
    )
    session.add(outing2)
    session.flush()
    create_new_version(outing2, contributor.id)
    update_feed_document_create(outing2, contributor.id)

    session.add(
        Association(
            parent_document_id=contributor.id,
            parent_document_type=USERPROFILE_TYPE,
            child_document_id=outing1.document_id,
            child_document_type=OUTING_TYPE,
        )
    )
    session.add(
        Association(
            parent_document_id=contributor.id,
            parent_document_type=USERPROFILE_TYPE,
            child_document_id=outing2.document_id,
            child_document_type=OUTING_TYPE,
        )
    )
    session.add(
        Association(
            parent_document_id=contributor2.id,
            parent_document_type=USERPROFILE_TYPE,
            child_document_id=outing2.document_id,
            child_document_type=OUTING_TYPE,
        )
    )

    session.add(
        Favourite(
            document_id=route1.document_id,
            document_type=ROUTE_TYPE,
            user_id=contributor.id,
        )
    )
    session.add(
        FavouriteLog(
            document_id=route1.document_id,
            document_type=ROUTE_TYPE,
            user_id=contributor.id,
            is_creation=True,
        )
    )

    session.flush()
    return Docs(
        contributor=contributor,
        contributor2=contributor2,
        map1=map1,
        waypoint1=waypoint1,
        route1=route1,
        outing1=outing1,
        outing2=outing2,
    )


def test_merge_user_accounts(session, user_ids, queue_config, docs):
    source_id = user_ids['contributor']
    target_id = user_ids['contributor2']

    # Check data before merging
    assert _count_area_associations(session, source_id) == 1

    assert _count_associations(session, source_id) == 2
    assert _count_associations(session, target_id) == 1

    assert _count_feed_entries(session, source_id) == 4
    assert _count_feed_entries(session, target_id) == 0
    assert _count_associated_feed_entries(session, source_id) == 4
    assert _count_associated_feed_entries(session, target_id) == 0

    assert _count_metadata_entries(session, source_id) == 5
    # the target has the history entry of its own profile
    assert _count_metadata_entries(session, target_id) == 1

    assert _is_registered_to_ml(session, docs.contributor)
    assert not _is_registered_to_ml(session, docs.contributor2)

    assert 1 == _count_favourites(session, source_id)
    assert 1 == _count_favourite_logs(session, source_id)
    assert 0 == _count_favourites(session, target_id)
    assert 0 == _count_favourite_logs(session, target_id)

    # Actually do the merge
    merge_user_accounts(source_id, target_id, queue_config)

    # Check data after merging
    assert _count_area_associations(session, source_id) == 0

    assert _count_associations(session, source_id) == 0
    assert _count_associations(session, target_id) == 2
    assert _count_association_logs(session, source_id) == 0

    assert _count_feed_entries(session, source_id) == 0
    assert _count_feed_entries(session, target_id) == 4
    assert _count_associated_feed_entries(session, source_id) == 0
    assert _count_associated_feed_entries(session, target_id) == 4

    assert _count_metadata_entries(session, source_id) == 0
    assert _count_metadata_entries(session, target_id) == 4 + 1

    assert not _is_registered_to_ml(session, docs.contributor)
    assert not _is_registered_to_ml(session, docs.contributor2)

    # Check that the profile document and archives have been deleted
    count = (
        session.query(UserProfile).filter(UserProfile.document_id == source_id).count()
    )
    assert 0 == count
    count = session.query(Document).filter(Document.document_id == source_id).count()
    assert 0 == count
    count = (
        session.query(DocumentLocale)
        .filter(DocumentLocale.document_id == source_id)
        .count()
    )
    assert 0 == count
    count = (
        session.query(DocumentGeometry)
        .filter(DocumentGeometry.document_id == source_id)
        .count()
    )
    assert 0 == count

    # Check the archives have been cleared too
    count = (
        session.query(ArchiveUserProfile)
        .filter(ArchiveUserProfile.document_id == source_id)
        .count()
    )
    assert 0 == count
    count = (
        session.query(ArchiveDocument)
        .filter(ArchiveDocument.document_id == source_id)
        .count()
    )
    assert 0 == count
    count = (
        session.query(ArchiveDocumentLocale)
        .filter(ArchiveDocumentLocale.document_id == source_id)
        .count()
    )
    assert 0 == count
    count = (
        session.query(ArchiveDocumentGeometry)
        .filter(ArchiveDocumentGeometry.document_id == source_id)
        .count()
    )
    assert 0 == count

    # Check that user account has been removed
    count = session.query(User).filter(User.id == source_id).count()
    assert 0 == count
    count = session.query(Token).filter(Token.userid == source_id).count()
    assert 0 == count

    # Check favourites have been transfered to the target user
    assert 0 == _count_favourites(session, source_id)
    assert 0 == _count_favourite_logs(session, source_id)
    assert 1 == _count_favourites(session, target_id)
    assert 1 == _count_favourite_logs(session, target_id)


def test_merge_not_served_from_the_cache(client, session, user_ids, queue_config, docs):
    # the documents show the target user, not the source one kept in the cache
    source_id = user_ids['contributor']
    moderator_id = user_ids['moderator']
    image = Image(
        filename='image.jpg',
        image_type='collaborative',
        locales=[DocumentLocale(lang='en', title='Summit')],
    )
    # by someone else: it shows the source user as the author of its outing only
    route = Route(
        activities=['skitouring'],
        geometry=DocumentGeometry(geom='SRID=3857;POINT(635961 5723624)'),
        locales=[RouteLocale(lang='en', title='North face')],
    )
    session.add_all([image, route])
    session.flush()
    create_new_version(image, source_id)
    create_new_version(route, moderator_id)
    session.add(Association.create(parent_document=route, child_document=docs.outing1))
    session.flush()

    outing_id = docs.outing1.document_id
    paths = [
        f'/images/{image.document_id}',
        f'/images/{image.document_id}/en/preview',
        f'/outings/{outing_id}',
        f'/outings/{outing_id}/en/preview',
        f'/document/{outing_id}/history/en',
        f'/document/{docs.waypoint1.document_id}/history/en',
        f'/routes/{route.document_id}',
    ]
    shown = f'"user_id":{source_id},'
    etags = {}
    for path in paths:
        answer = client.get(path, status=200)
        assert shown in answer.text.replace(' ', '').replace('}', ',}'), path
        etags[path] = answer.headers['ETag']

    merge_user_accounts(source_id, user_ids['contributor2'], queue_config)
    session.flush()
    session.expire_all()

    for path, etag in etags.items():
        answer = client.get(path, headers={'If-None-Match': etag}, status=200)
        assert shown not in answer.text.replace(' ', '').replace('}', ',}'), path


def test_merge_favourite_folders(session, user_ids, queue_config, docs):
    source_id = user_ids['contributor']
    target_id = user_ids['contributor2']
    source_a = FavouriteFolder(user_id=source_id, name='A', position=0)
    source_b = FavouriteFolder(user_id=source_id, name='B', position=1)
    target_b = FavouriteFolder(user_id=target_id, name='B', position=0)
    session.add_all([source_a, source_b, target_b])
    session.flush()
    # route1 is already a favourite of the source (docs), without folder
    session.query(Favourite).filter(Favourite.user_id == source_id).update(
        {Favourite.folder_id: source_a.id}
    )
    session.add_all(
        [
            Favourite(
                user_id=source_id,
                document_id=docs.waypoint1.document_id,
                document_type=WAYPOINT_TYPE,
                folder_id=source_b.id,
            ),
            Favourite(
                user_id=source_id,
                document_id=docs.outing1.document_id,
                document_type=OUTING_TYPE,
            ),
            # also a favourite of the target: the target's one is kept
            Favourite(
                user_id=target_id,
                document_id=docs.outing1.document_id,
                document_type=OUTING_TYPE,
                folder_id=target_b.id,
            ),
        ]
    )
    session.flush()
    source_a_id, source_b_id = source_a.id, source_b.id

    merge_user_accounts(source_id, target_id, queue_config)
    session.expire_all()

    folders = (
        session.query(
            FavouriteFolder.id, FavouriteFolder.name, FavouriteFolder.position
        )
        .filter(FavouriteFolder.user_id == target_id)
        .order_by(FavouriteFolder.position)
        .all()
    )
    # B merged into the target's one, A moved after it
    assert folders == [(target_b.id, 'B', 0), (source_a_id, 'A', 1)]
    assert session.get(FavouriteFolder, source_b_id) is None
    assert (
        session.query(FavouriteFolder)
        .filter(FavouriteFolder.user_id == source_id)
        .count()
        == 0
    )
    favourites = {
        f.document_id: (f.document_type, f.folder_id)
        for f in session.query(Favourite).filter(Favourite.user_id == target_id)
    }
    assert favourites == {
        docs.route1.document_id: (ROUTE_TYPE, source_a_id),
        docs.waypoint1.document_id: (WAYPOINT_TYPE, target_b.id),
        docs.outing1.document_id: (OUTING_TYPE, target_b.id),
    }
    # a log entry for each transferred favourite, with its type
    logs = {
        (log.document_id, log.document_type)
        for log in session.query(FavouriteLog).filter(FavouriteLog.user_id == target_id)
    }
    assert logs == {
        (docs.route1.document_id, ROUTE_TYPE),
        (docs.waypoint1.document_id, WAYPOINT_TYPE),
    }


def _count_favourites(session, user_id):
    return session.query(Favourite).filter(Favourite.user_id == user_id).count()


def _count_favourite_logs(session, user_id):
    return session.query(FavouriteLog).filter(FavouriteLog.user_id == user_id).count()


def _count_area_associations(session, user_id):
    return (
        session.query(AreaAssociation)
        .filter(AreaAssociation.document_id == user_id)
        .count()
    )


def _count_associations(session, user_id):
    return (
        session.query(Association)
        .filter(
            or_(
                Association.parent_document_id == user_id,
                Association.child_document_id == user_id,
            )
        )
        .count()
    )


def _count_association_logs(session, user_id):
    return (
        session.query(AssociationLog)
        .filter(
            or_(
                AssociationLog.parent_document_id == user_id,
                AssociationLog.child_document_id == user_id,
                AssociationLog.user_id == user_id,
            )
        )
        .count()
    )


def _count_feed_entries(session, user_id):
    return (
        session.query(DocumentChange).filter(DocumentChange.user_id == user_id).count()
    )


def _count_associated_feed_entries(session, user_id):
    return (
        session.query(DocumentChange)
        .filter(any_(DocumentChange.user_ids) == user_id)
        .count()
    )


def _count_metadata_entries(session, user_id):
    return (
        session.query(HistoryMetaData)
        .filter(HistoryMetaData.user_id == user_id)
        .count()
    )


def _is_registered_to_ml(session, user):
    return session.query(exists().where(Mailinglist.email == user.email)).scalar()
