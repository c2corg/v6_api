import re

from pydantic import ConfigDict, Field, StrictBool, create_model

from c2corg_api import DBSession
from c2corg_api.models.common.attributes import mailinglists as valid_mailinglists
from c2corg_api.models.mailinglist import Mailinglist
from c2corg_api.models.user import User
from c2corg_api.views.resource import write
from c2corg_api.web.responses.users import Empty


def validate_mailinglist_statuses(request, **kwargs):
    mailinglists = {}
    data = request.json_body
    for ml in data:
        if ml not in valid_mailinglists:
            request.errors.add('body', ml, f'Mailing list `{ml}` does not exist')
        elif not isinstance(data[ml], bool):
            request.errors.add(
                'body',
                ml,
                f'Status `{data[ml]}` of mailing list `{ml}` should be boolean',
            )
        else:
            mailinglists[ml] = data[ml]
    request.validated['mailinglists'] = mailinglists


# The body of POST /users/mailinglists: an unknown list, or a status that is
# not a boolean, 422. A list left out is unchanged.
MailinglistStatuses = create_model(
    'MailinglistStatuses',
    __config__=ConfigDict(
        extra='forbid',
        json_schema_extra={
            'description': 'The lists to subscribe to (`true`) or to '
            'unsubscribe from (`false`); the lists left out are unchanged. An '
            'unknown list, or a status that is not a boolean: 422.',
            'examples': [{'avalanche': True, 'lawinen': False}],
        },
    ),
    **{
        # the names of the lists are no Python names: as aliases; a factory,
        # so that no default is shown (leaving a list out changes nothing)
        re.sub(r'\W', '_', name): (
            StrictBool,
            Field(default_factory=lambda: None, alias=name, title=name),
        )
        for name in valid_mailinglists
    },
)


@write(
    validators=[validate_mailinglist_statuses],
    permission='authenticated',
    json=True,
    body=MailinglistStatuses,
)
def update_mailinglists(request):
    """Update mailinglist subscription statuses.

    Request:
        `POST` `/users/mailinglists`
        {'avalanche': False, 'lawinen': True, 'valanghe': False}

    """
    user_id = request.authenticated_userid
    user = DBSession.get(User, user_id)

    subscribed_lists = (
        DBSession.query(Mailinglist).filter(Mailinglist.user_id == user_id).all()
    )
    subscribed_lists = {list.listname: list for list in subscribed_lists}
    subscribed_listnames = set(subscribed_lists.keys())

    lists_to_add = []
    removed_lists = False
    data = request.validated['mailinglists']
    for listname in data:
        subscribe_status = data.get(listname, False)
        if subscribe_status and listname not in subscribed_listnames:
            # Add list
            lists_to_add.append(
                Mailinglist(
                    listname=listname, email=user.email, user_id=user_id, user=user
                )
            )
        elif not subscribe_status and listname in subscribed_listnames:
            # Remove list
            removed_lists = True
            DBSession.delete(subscribed_lists[listname])

    if lists_to_add:
        DBSession.add_all(lists_to_add)
    if lists_to_add or removed_lists:
        DBSession.flush()
    return {}


def read_mailinglists(request):
    """Get the mailinglists subscriptions of the authenticated user.

    Request:
        `GET` `/users/mailinglists`

    Example response:

        {'avalanche': False, 'lawinen': True, 'valanghe': False, ...}

    """
    user_id = request.authenticated_userid
    res = (
        DBSession.query(Mailinglist.listname)
        .filter(Mailinglist.user_id == user_id)
        .all()
    )
    subscribed_mailinglists = [list[0] for list in res]

    return {ml: ml in subscribed_mailinglists for ml in valid_mailinglists}


# its answer, for the OpenAPI document (web.openapi.document_responses)
update_mailinglists.response_schema = Empty
