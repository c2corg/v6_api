"""The actions of the users: associations, follows, blocks, preferences, tags."""
# The routes call the functions of views/ through web.handlers, with the
# checks their decorators declare (see web.documents.include_document_writes).

from c2corg_api.views.association import add_association, remove_association
from c2corg_api.views.favourite import add_favourite, remove_favourite
from c2corg_api.views.user_block import block_user, unblock_user
from c2corg_api.views.user_follow import follow_user, unfollow_user
from c2corg_api.views.user_mailinglists import update_mailinglists
from c2corg_api.views.user_preferences import update_preferences
from c2corg_api.views.user_removal import (
    cancel_removal_request,
    create_removal_request,
    unvalidate_removal_request,
    update_removal_request,
    validate_removal_request,
)
from c2corg_api.views.user_ui_preferences import update_ui_preferences
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.documents import handler_arguments, include_handler_write

# (path, HTTP method, function, tag, summary)
WRITES = [
    (
        '/associations',
        'POST',
        add_association,
        tags.ASSOCIATIONS_AND_HISTORY,
        'Associate two documents',
    ),
    (
        '/associations',
        'DELETE',
        remove_association,
        tags.ASSOCIATIONS_AND_HISTORY,
        'Remove the association of two documents',
    ),
    ('/users/follow', 'POST', follow_user, tags.USERS, 'Follow a user'),
    ('/users/unfollow', 'POST', unfollow_user, tags.USERS, 'Unfollow a user'),
    ('/users/block', 'POST', block_user, tags.MODERATION, 'Block a user'),
    ('/users/unblock', 'POST', unblock_user, tags.MODERATION, 'Unblock a user'),
    (
        '/users/removals',
        'POST',
        create_removal_request,
        tags.MODERATION,
        'Request the removal of a user account',
    ),
    (
        '/users/removals/{id:int}',
        'PUT',
        update_removal_request,
        tags.MODERATION,
        'Change the forum discussion of a removal request',
    ),
    (
        '/users/removals/{id:int}/validate',
        'POST',
        validate_removal_request,
        tags.MODERATION,
        'Validate a side of a removal request',
    ),
    (
        '/users/removals/{id:int}/unvalidate',
        'POST',
        unvalidate_removal_request,
        tags.MODERATION,
        'Cancel the validation of a side of a removal request',
    ),
    (
        '/users/removals/{id:int}/cancel',
        'POST',
        cancel_removal_request,
        tags.MODERATION,
        'Cancel a removal request',
    ),
    (
        '/users/preferences',
        'POST',
        update_preferences,
        tags.ACCOUNT,
        'Update the filters of your feed',
    ),
    (
        '/users/mailinglists',
        'POST',
        update_mailinglists,
        tags.ACCOUNT,
        'Update your mailing list subscriptions',
    ),
    (
        '/users/ui-preferences',
        'PATCH',
        update_ui_preferences,
        tags.ACCOUNT,
        'Update your UI preferences',
    ),
]


# the former routes of the favourites, for the clients not updated yet (see
# web.favourites): (path, function, operation id, summary)
TAG_WRITES = [
    (
        '/tags/add',
        add_favourite,
        'tag_document',
        'Add a document to your favourites (former route)',
    ),
    (
        '/tags/remove',
        remove_favourite,
        'untag_document',
        'Remove a document from your favourites (former route)',
    ),
]


def include(app):
    """Add the routes of this module to the FastAPI application."""
    for path, http_method, function, tag, summary in WRITES:
        include_handler_write(
            app,
            path,
            http_method,
            function,
            *handler_arguments(function),
            tag=tag,
            summary=summary,
        )
    for path, function, operation_id, summary in TAG_WRITES:
        include_handler_write(
            app,
            path,
            'POST',
            function,
            *handler_arguments(function),
            tag=tags.FAVOURITES,
            summary=summary,
            operation_id=operation_id,
        )
