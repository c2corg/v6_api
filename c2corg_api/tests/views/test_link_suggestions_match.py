"""The suggestions of internal links of a text being edited, for every contributor."""

from sqlalchemy import func, select

from c2corg_api.linksuggest import runs
from c2corg_api.models.link_suggestion import LinkSuggestion, LinkSuggestionDecision
from c2corg_api.models.user import User
from c2corg_api.models.waypoint import Waypoint, WaypointLocale
from c2corg_api.tests import auth_headers
from c2corg_api.tests.linksuggest.test_runs import (  # noqa: F401
    T0,
    X,
    Y,
    data,
    session,
    waypoint,
)
from c2corg_api.tests.views.test_link_suggestions import fresh, moderator

PATH = '/documents/link-suggestions/match'

TEXT = (
    'Monter au Refuge du Carro puis gagner la Pointe de la Galise. '
    "Rien à voir avec l'Aiguille Percée."
)


def contributor():
    return auth_headers(username='contributor')


def match(client, body, status=200, headers=None):
    return client.post_json(
        PATH, body, headers=contributor() if headers is None else headers, status=status
    )


def route_body(data, **changes):  # noqa: F811
    body = {
        'document_id': data['route'],
        'document_type': 'r',
        'lang': 'fr',
        'fields': {'description': TEXT},
        'associations': [data['galise'], data['carro']],
    }
    body.update(changes)
    return body


def by_target(body):
    return {s['target']['document_id']: s for s in body['suggestions']}


def test_match(client, session, data):  # noqa: F811
    body = match(client, route_body(data)).json

    assert body['analysed'] is True
    found = by_target(body)
    # not the summit 100 km away
    assert set(found) == {data['carro'], data['galise']}
    carro = found[data['carro']]
    assert carro == {
        'field': 'description',
        'start': TEXT.index('Refuge du Carro'),
        'end': TEXT.index('Refuge du Carro') + len('Refuge du Carro'),
        'matched': 'Refuge du Carro',
        'target': {
            'document_id': data['carro'],
            'document_type': 'w',
            'waypoint_type': 'hut',
            'title': 'Refuge du Carro',
            'title_prefix': None,
            'elevation': 2000,
            'areas': [],
        },
    }
    # in the order of the text
    assert [s['target']['document_id'] for s in body['suggestions']] == [
        data['carro'],
        data['galise'],
    ]


def test_match_stores_nothing(client, session, data, user_ids):  # noqa: F811
    match(client, route_body(data))

    session.expire_all()
    assert (
        session.execute(select(func.count()).select_from(LinkSuggestion)).scalar() == 0
    )
    assert (
        session.execute(
            select(func.count()).select_from(LinkSuggestionDecision)
        ).scalar()
        == 0
    )
    # nor counted in the write quota of the account: a bucket of its own
    assert session.get(User, user_ids['contributor']).ratelimit_remaining is None


def test_match_the_text_and_associations_of_the_editor(client, session, data):  # noqa: F811
    text = 'Monter au refuge puis à la Pointe de la Galise.'

    # the only hut associated in the editor (not saved): "au refuge" is it
    body = match(client, route_body(data, fields={'description': text})).json
    hut = by_target(body)[data['carro']]
    assert hut['matched'] == 'refuge'
    # in the order of the text, the generic word first
    starts = [s['start'] for s in body['suggestions']]
    assert starts == sorted(starts) and starts[0] == hut['start']
    assert all(text[s['start'] : s['end']] == s['matched'] for s in body['suggestions'])

    # without it, no hut to name
    body = match(
        client,
        route_body(data, fields={'description': text}, associations=[data['galise']]),
    ).json
    assert set(by_target(body)) == {data['galise']}


def test_match_a_document_being_created(client, session, data):  # noqa: F811
    body = match(
        client,
        route_body(
            data,
            document_id=None,
            point=[X + 1000, Y],
            associations=[data['galise'], data['carro']],
        ),
    ).json
    assert set(by_target(body)) == {data['carro'], data['galise']}

    # without associations: the waypoints around its point
    body = match(
        client, route_body(data, document_id=None, point=[X, Y], associations=[])
    )
    assert set(by_target(body.json)) == {data['carro'], data['galise']}


def test_match_leaves_the_linked_ones(client, session, data):  # noqa: F811
    text = TEXT.replace(
        'Refuge du Carro', f'[[waypoints/{data["carro"]}|Refuge du Carro]]'
    )
    body = match(client, route_body(data, fields={'description': text})).json
    assert set(by_target(body)) == {data['galise']}


def test_match_gives_every_mention(client, session, data):  # noqa: F811
    words = 'Refuge du Carro'
    link = f'[[waypoints/{data["carro"]}|{words}]]'
    for first in (words, link):
        text = f'Gagner le {words}.\n\nDormir au {first}.\n\nDescendre au {words}.'
        body = match(client, route_body(data, fields={'description': text})).json
        assert [s['target']['document_id'] for s in body['suggestions']] == (
            [data['carro']] * (3 if first == words else 2)
        )
        for s in body['suggestions']:
            assert text[s['start'] : s['end']] == words


def test_match_leaves_out_the_moderators_dismissals(client, session, data):  # noqa: F811
    runs.full_run(session, runs.State(), T0)
    galise = fresh(session, data['route'])[('add', data['galise'])]
    client.post_json(
        '/documents/link-suggestions/dismiss',
        {'id': galise.id, 'reason': 'wrong_target'},
        headers=moderator(),
        status=200,
    )

    body = match(client, route_body(data)).json
    assert set(by_target(body)) == {data['carro']}

    # the pair only: in another language, it is suggested
    body = match(client, route_body(data, lang='it')).json
    assert data['galise'] in by_target(body)


def test_match_leaves_out_the_names_set_aside(client, session, data):  # noqa: F811
    runs.full_run(session, runs.State(), T0)
    key = fresh(session, data['route'])[('add', data['carro'])].key
    client.post_json(
        '/documents/link-suggestions/name',
        {'key': key, 'action': 'block'},
        headers=moderator(),
        status=200,
    )
    body = match(client, route_body(data)).json
    assert set(by_target(body)) == {data['galise']}

    # a name to check is suggested as the others: no level is shown
    client.post_json(
        '/documents/link-suggestions/name',
        {'key': key, 'action': 'check'},
        headers=moderator(),
        status=200,
    )
    body = match(client, route_body(data)).json
    assert data['carro'] in by_target(body)


def test_match_title_in_the_language_of_the_text(client, session, data):  # noqa: F811
    hut = session.get(Waypoint, data['carro'])
    hut.locales.append(WaypointLocale(lang='it', title='Rifugio del Carro'))
    session.flush()

    text = 'Salire al Rifugio del Carro.'
    body = match(client, route_body(data, lang='it', fields={'description': text})).json
    assert by_target(body)[data['carro']]['target']['title'] == 'Rifugio del Carro'


def test_match_documents_not_analysed(client, session, data):  # noqa: F811
    # a personal article
    body = match(
        client,
        {
            'document_id': data['personal'],
            'document_type': 'c',
            'lang': 'fr',
            'fields': {'description': 'Au Refuge du Carro.'},
            'associations': [data['carro']],
        },
    ).json
    assert body == {'analysed': False, 'suggestions': []}

    # an article being created, personal or of a type not said
    for article_type in ('personal', None):
        body = match(
            client,
            {
                'document_type': 'c',
                'article_type': article_type,
                'lang': 'fr',
                'fields': {'description': 'Au Refuge du Carro.'},
                'associations': [data['carro']],
            },
        ).json
        assert body['analysed'] is False

    # a collaborative one is
    body = match(
        client,
        {
            'document_type': 'c',
            'article_type': 'collab',
            'lang': 'fr',
            'fields': {'description': 'Au Refuge du Carro.'},
            'associations': [data['carro']],
        },
    ).json
    assert data['carro'] in by_target(body)


def test_match_refused(client, session, data):  # noqa: F811
    # signed in only
    client.post_json(PATH, route_body(data), status=403)
    # an outing is never analysed
    match(client, route_body(data, document_type='o'), status=422)
    match(client, route_body(data, lang='xx'), status=422)
    match(client, route_body(data, fields={'participants': 'x'}), status=400)
    match(client, route_body(data, fields={'description': 'x' * 200_001}), status=400)
    match(client, route_body(data, point=[1.0]), status=400)
    # beyond the extent of EPSG:3857
    match(client, route_body(data, point=[0, 1e10]), status=400)
    match(client, route_body(data, associations=list(range(1, 502))), status=400)


def test_match_a_target_far_away_is_not_read(client, session, data, user_ids):  # noqa: F811
    # 60 km of Web Mercator away, about 42 km at this latitude, alone of its
    # name: farther than the 30 km of the "far" rule
    waypoint(session, user_ids['contributor'], 'Grand Pic Lointain', 'summit', 60)
    text = 'Vue sur le Grand Pic Lointain.'
    body = match(client, route_body(data, fields={'description': text})).json
    assert body['suggestions'] == []

    # 20 km of Web Mercator away, about 14 km: found
    near = waypoint(session, user_ids['contributor'], 'Petit Pic Voisin', 'summit', 20)
    text = 'Vue sur le Petit Pic Voisin.'
    body = match(client, route_body(data, fields={'description': text})).json
    assert set(by_target(body)) == {near.document_id}


def test_match_a_target_near_a_merged_point(client, session, data, user_ids):  # noqa: F811
    # a book being created 4 km of Web Mercator from its associated hut (searched
    # around once): a summit 40 km from the hut (about 28 km), 44 km from the
    # book (about 31 km), is near the hut, so read
    summit = waypoint(session, user_ids['contributor'], 'Pic du Bout', 'summit', 42)
    body = {
        'document_id': None,
        'document_type': 'b',
        'lang': 'fr',
        'fields': {'description': 'Vue sur le Pic du Bout.'},
        'associations': [data['carro']],
        'point': [X - 2000, Y],
    }
    assert summit.document_id in by_target(match(client, body).json)


def test_match_a_link_of_a_very_long_id(client, session, data):  # noqa: F811
    # not a link (an id of 5000 digits): no error, nothing linked
    text = '[[waypoints/' + '1' * 5000 + '|Refuge du Carro]] ' + TEXT
    match(client, route_body(data, fields={'description': text}))
