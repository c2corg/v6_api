"""The UI preferences of a user, kept for them on all their devices (#2694)."""
# A free-form store the UI reads and writes without API changes: what the
# user closed or already saw (a banner, the welcome tour). The settings of a
# device (theme, text size, map) stay in the browser. Stored in
# users.user.ui_preferences as {key: {"v": value, "t": when stored}}: `t` is
# set here, never by the client, so that the UI can merge two devices key by
# key (the most recent value wins).

import datetime
import hashlib
import json
import re
from typing import Annotated

from pydantic import Field, JsonValue, RootModel, StringConstraints

from c2corg_api import DBSession
from c2corg_api.models.user import User
from c2corg_api.views import etag_cache
from c2corg_api.views.resource import extract_body, write
from c2corg_api.web.responses.users import UiPreferences

KEY_PATTERN = re.compile(r'^[a-z0-9_.-]{1,64}$')
MAX_KEYS = 100
# the stored JSON, timestamps included
MAX_BYTES = 16 * 1024


# the body of a change, for the OpenAPI document; checked by validate_changes
UiPreferencesChanges = RootModel[
    Annotated[
        dict[
            Annotated[str, StringConstraints(pattern=KEY_PATTERN.pattern)],
            JsonValue,
        ],
        Field(
            min_length=1,
            max_length=MAX_KEYS,
            description='The new value of each key given, null to remove it; '
            'the other keys are kept.',
        ),
    ]
]


def _has_nul(value):
    """Tell whether a JSON value has a NUL character, which JSONB refuses."""
    # in a string, or in a key of a nested object
    if isinstance(value, str):
        return '\x00' in value
    if isinstance(value, dict):
        return any(_has_nul(k) or _has_nul(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_has_nul(item) for item in value)
    return False


def _size(preferences):
    """Return the size in bytes of the stored preferences."""
    return len(json.dumps(preferences, separators=(',', ':')).encode('utf-8'))


def _etag(preferences):
    """Return the entity tag of the preferences: a hash of their content."""
    # The JSON is canonical (sorted keys): the same preferences give the same
    # tag, whatever the order PostgreSQL returns them in.
    content = json.dumps(preferences, separators=(',', ':'), sort_keys=True)
    return hashlib.sha256(content.encode('utf-8')).hexdigest()[:32]


def validate_changes(request, **kwargs):
    """Check the body of a change: an object of valid key names."""
    body = extract_body(request)
    if request.invalid:
        # not a JSON body: extract_body reported it
        return
    if not isinstance(body, dict) or not body:
        request.errors.add('body', 'body', 'Expected an object of preferences')
        return
    if len(body) > MAX_KEYS:
        request.errors.add('body', 'body', f'At most {MAX_KEYS} preferences')
        return
    for key, value in body.items():
        # fullmatch: `$` of match() accepts a key ending with a newline
        if not KEY_PATTERN.fullmatch(key):
            request.errors.add(
                'body', key, f'Invalid key, expected {KEY_PATTERN.pattern}'
            )
        elif _has_nul(value):
            request.errors.add('body', key, 'The NUL character cannot be stored')
    request.validated['changes'] = body


# read by the OpenAPI document (schemas.base.body_validator does the same)
validate_changes.schema = UiPreferencesChanges


def read_ui_preferences(request):
    """Return the UI preferences of the authenticated user."""
    # `If-None-Match` with the ETag of the last answer: a 304 when nothing
    # changed. `no-cache`: the browser keeps the answer but asks each time,
    # with the ETag it has; `private`: no shared cache keeps it.
    user = DBSession.get(User, request.authenticated_userid)
    preferences = user.ui_preferences
    request.response.headers['Cache-Control'] = 'private, no-cache'
    etag_cache(request, _etag(preferences))
    return preferences


@write(validators=[validate_changes], permission='authenticated', json=True)
def update_ui_preferences(request):
    """Merge changes into the UI preferences of the authenticated user."""
    # {key: value}: the value of each key given replaces the stored one, a
    # null value removes the key, the keys not given are kept. The row is
    # locked until the end of the request: two devices or two tabs writing at
    # once both see their keys kept.
    # populate_existing: the user may already be in the session, read before
    # the lock
    user = DBSession.get(
        User,
        request.authenticated_userid,
        with_for_update=True,
        populate_existing=True,
    )
    stored = dict(user.ui_preferences)
    now = datetime.datetime.now(datetime.UTC).isoformat(timespec='milliseconds')
    for key, value in request.validated['changes'].items():
        if value is None:
            stored.pop(key, None)
        else:
            stored[key] = {'v': value, 't': now}

    if len(stored) > MAX_KEYS:
        request.errors.add('body', 'body', f'At most {MAX_KEYS} preferences stored')
        return None
    if _size(stored) > MAX_BYTES:
        request.errors.add('body', 'body', f'At most {MAX_BYTES} bytes stored')
        return None

    # a new dict: a change made in place would not be saved
    user.ui_preferences = stored
    return stored


# the answer, for the OpenAPI document (web.responses)
update_ui_preferences.response_schema = UiPreferences
