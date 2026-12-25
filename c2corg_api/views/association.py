from sqlalchemy.sql.expression import exists

from c2corg_api.httpexceptions import HTTPBadRequest
from c2corg_api.models import DBSession
from c2corg_api.models.association import (
    Association,
    exists_already,
)
from c2corg_api.models.cache_version import update_cache_version_associations
from c2corg_api.models.common.associations import valid_associations
from c2corg_api.models.document import Document
from c2corg_api.models.feed import update_feed_association_update
from c2corg_api.models.outing import OUTING_TYPE
from c2corg_api.models.participant_notification import (
    schedule_participant_notification,
)
from c2corg_api.models.route import ROUTE_TYPE, Route
from c2corg_api.models.user_profile import USERPROFILE_TYPE
from c2corg_api.models.waypoint import WAYPOINT_TYPE, Waypoint
from c2corg_api.schemas.association import AssociationSchema, association_schema
from c2corg_api.schemas.base import body_validator
from c2corg_api.scripts.es import sync
from c2corg_api.search.notify_sync import notify_es_syncer
from c2corg_api.views.resource import write
from c2corg_api.views.route import update_pt_rating
from c2corg_api.views.validation import (
    check_image_keeps_a_document,
    check_permission_for_association_removal,
    validate_association_permission,
)
from c2corg_api.web import examples
from c2corg_api.web.responses import Empty


def validate_association(request, **kwargs):
    """Check that the documents exist and can be associated.

    Check if the given documents exist and if an association between the
    two document types is valid.
    """
    parent_document_id = request.validated.get('parent_document_id')
    child_document_id = request.validated.get('child_document_id')

    parent_document_type = None
    if parent_document_id:
        parent_document_type = (
            DBSession.query(Document.type)
            .filter(Document.document_id == parent_document_id)
            .filter(Document.redirects_to.is_(None))
            .scalar()
        )
        if not parent_document_type:
            request.errors.add(
                'body',
                'parent_document_id',
                'parent document does not exist or is redirected',
            )

    child_document_type = None
    if child_document_id:
        child_document_type = (
            DBSession.query(Document.type)
            .filter(Document.document_id == child_document_id)
            .filter(Document.redirects_to.is_(None))
            .scalar()
        )
        if not child_document_type:
            request.errors.add(
                'body',
                'child_document_id',
                'child document does not exist or is redirected',
            )

    if parent_document_type and child_document_type:
        request.validated['parent_document_type'] = parent_document_type
        request.validated['child_document_type'] = child_document_type

        association_type = (parent_document_type, child_document_type)
        if association_type not in valid_associations:
            request.errors.add('body', 'association', 'invalid association type')
        else:
            validate_association_permission(
                request,
                parent_document_id,
                parent_document_type,
                child_document_id,
                child_document_type,
            )


@write(
    validators=[body_validator(AssociationSchema), validate_association],
    permission='authenticated',
    json=True,
)
def add_association(request):
    association = association_schema.objectify(request.validated)
    association.parent_document_type = request.validated['parent_document_type']
    association.child_document_type = request.validated['child_document_type']

    if exists_already(association):
        raise HTTPBadRequest('association (or its back-link) exists already')

    DBSession.add(association)
    DBSession.add(association.get_log(request.authenticated_userid))
    schedule_participant_notification(association, request.authenticated_userid)
    _update_route_pt_rating(association)

    update_cache_version_associations(
        [
            {
                'parent_id': association.parent_document_id,
                'parent_type': association.parent_document_type,
                'child_id': association.child_document_id,
                'child_type': association.child_document_type,
            }
        ],
        [],
    )

    notify_es_syncer_if_needed(association, request)
    update_feed_association_update(
        association.parent_document_id,
        association.parent_document_type,
        association.child_document_id,
        association.child_document_type,
        request.authenticated_userid,
    )

    return {}


@write(
    validators=[body_validator(AssociationSchema)],
    permission='authenticated',
    json=True,
)
def remove_association(request):
    association_in = association_schema.objectify(request.validated)

    association = _load(request, association_in)
    if association is None:
        # also accept {parent_document_id: y, child_document_id: x} when
        # for an association {parent_document_id: x, child_document_id: x}
        association_in = Association(
            parent_document_id=association_in.child_document_id,
            child_document_id=association_in.parent_document_id,
        )
        association = _load(request, association_in)
        if association is None:
            raise HTTPBadRequest('association does not exist')

    _check_required_associations(association, _allows_orphan(request))
    check_permission_for_association_removal(request, association)

    log = association.get_log(request.authenticated_userid, is_creation=False)

    DBSession.delete(association)
    DBSession.add(log)
    _update_route_pt_rating(association)

    update_cache_version_associations(
        [],
        [
            {
                'parent_id': association.parent_document_id,
                'parent_type': association.parent_document_type,
                'child_id': association.child_document_id,
                'child_type': association.child_document_type,
            }
        ],
    )

    notify_es_syncer_if_needed(association, request)
    update_feed_association_update(
        association.parent_document_id,
        association.parent_document_type,
        association.child_document_id,
        association.child_document_type,
        request.authenticated_userid,
    )

    return {}


def _load(request, association_in):
    return DBSession.get(
        Association,
        (association_in.parent_document_id, association_in.child_document_id),
    )


def _allows_orphan(request):
    """Tell whether a moderator asked to leave the image orphan."""
    # ?allow_orphan=true: the moderator confirmed, the image then shows in the
    # orphan images tab (views.image_orphans); ignored for the other users
    return request.params.get('allow_orphan') == 'true' and request.has_permission(
        'moderator'
    )


def _check_required_associations(association, allow_orphan=False):
    if _is_main_waypoint_association(association):
        raise HTTPBadRequest(
            'as the main waypoint of the route, this waypoint can not be disassociated'
        )
    elif _is_last_parent(association, WAYPOINT_TYPE, ROUTE_TYPE):
        raise HTTPBadRequest(
            'as the last waypoint of the route, this waypoint can not be disassociated'
        )
    elif _is_last_parent(association, ROUTE_TYPE, OUTING_TYPE):
        raise HTTPBadRequest(
            'as the last route of the outing, this route can not be disassociated'
        )
    elif _is_last_parent(association, USERPROFILE_TYPE, OUTING_TYPE):
        raise HTTPBadRequest(
            'as the last user of the outing, this user can not be disassociated'
        )
    if not allow_orphan:
        check_image_keeps_a_document(association)


def _is_main_waypoint_association(association):
    return DBSession.query(
        exists()
        .where(Route.document_id == association.child_document_id)
        .where(Route.main_waypoint_id == association.parent_document_id)
    ).scalar()


def _is_last_parent(association, parent_type, child_type):
    """Tell whether the association links the child to its last parent of this type."""
    if not (
        association.parent_document_type == parent_type
        and association.child_document_type == child_type
    ):
        # other association type, nothing to check
        return False

    child_has_other_parents = (
        exists()
        .where(Association.parent_document_type == parent_type)
        .where(Association.child_document_type == child_type)
        .where(Association.parent_document_id != association.parent_document_id)
        .where(Association.child_document_id == association.child_document_id)
    )

    return not DBSession.query(child_has_other_parents).scalar()


def _update_route_pt_rating(association):
    """Update the public transportation rating of a route (un)linked to an access."""
    # it is computed from the access waypoints of the route, as when the route
    # is saved (views.route.update_linked_attributes)
    if (association.parent_document_type, association.child_document_type) != (
        WAYPOINT_TYPE,
        ROUTE_TYPE,
    ):
        return
    waypoint = DBSession.get(Waypoint, association.parent_document_id)
    if waypoint.waypoint_type == 'access':
        update_pt_rating(DBSession.get(Route, association.child_document_id))


def notify_es_syncer_if_needed(association, request):
    if sync.requires_updates(association):
        notify_es_syncer(request.registry.queue_config)


# their answers, for the OpenAPI document (web.openapi.document_responses)
add_association.response_schema = Empty
remove_association.response_schema = Empty
# the examples of their bodies, for the OpenAPI document (web.openapi)
add_association.body_examples = examples.ASSOCIATION
remove_association.body_examples = examples.ASSOCIATION
