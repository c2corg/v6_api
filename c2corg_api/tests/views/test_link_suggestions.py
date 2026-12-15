"""The routes of the suggestions of internal links (moderation)."""

from sqlalchemy import select

from c2corg_api.linksuggest import runs
from c2corg_api.models.link_suggestion import (
    LinkSuggestion,
    LinkSuggestionDecision,
    LinkSuggestionKeyOverride,
)
from c2corg_api.tests import auth_headers
from c2corg_api.tests.linksuggest.test_runs import T0, data, session  # noqa: F401
from c2corg_api.tests.linksuggest.test_runs import suggestions as stored


def moderator():
    return auth_headers(username='moderator')


def fresh(session, doc_id):  # noqa: F811
    """The suggestions stored, as the requests left them."""
    session.expire_all()
    return stored(session, doc_id)


def suggested(session, data):  # noqa: F811
    runs.full_run(session, runs.State(), T0)
    return fresh(session, data['route'])


def route_locale(body, route_id):
    return next(
        locale
        for locale in body['locales']
        if locale['document']['document_id'] == route_id
    )


def test_reserved_to_the_moderators(client, session, data):  # noqa: F811
    headers = auth_headers(username='contributor')
    client.get('/documents/link-suggestions', headers=headers, status=403)
    client.get('/documents/link-suggestions', status=403)


def test_list(client, session, data):  # noqa: F811
    suggested(session, data)

    body = client.get(
        '/documents/link-suggestions?doc_type=r&lang=fr',
        headers=moderator(),
        status=200,
    ).json

    assert body['total'] >= 1
    assert body['counts']['high'] >= 2
    locale = route_locale(body, data['route'])
    assert locale['lang'] == 'fr'
    assert locale['document']['title'] == 'Face N'
    assert locale['document']['title_prefix'] == 'Pointe de la Galise'
    carro = next(
        s for s in locale['suggestions'] if s['target']['document_id'] == data['carro']
    )
    assert carro['action'] == 'add'
    assert carro['matched'] == 'Refuge du Carro'
    assert carro['target']['title'] == 'Refuge du Carro'
    assert carro['target']['document_type'] == 'w'
    assert carro['excerpt'].startswith('Monter au Refuge du Carro')
    assert carro['stale'] is False

    # the filters
    body = client.get(
        '/documents/link-suggestions?doc_type=r&level=check',
        headers=moderator(),
        status=200,
    ).json
    assert all(
        locale['document']['document_id'] != data['route'] for locale in body['locales']
    )


def test_document(client, session, data):  # noqa: F811
    suggested(session, data)

    body = client.get(
        f'/documents/link-suggestions/{data["route"]}', headers=moderator(), status=200
    ).json

    assert body['document']['document_id'] == data['route']
    [locale] = body['locales']
    assert locale['fields']['description'].startswith('Monter au Refuge du Carro')
    assert {s['target']['document_id'] for s in locale['suggestions']} == {
        data['carro'],
        data['galise'],
    }
    for s in locale['suggestions']:
        assert locale['fields'][s['field']][s['start'] : s['end']] == s['matched']


def test_dismiss(client, session, data):  # noqa: F811
    suggestion = suggested(session, data)[('add', data['galise'])]
    suggestion_id = suggestion.id

    body = client.post_json(
        '/documents/link-suggestions/dismiss',
        {'id': suggestion_id, 'reason': 'not_useful'},
        headers=moderator(),
        status=200,
    ).json

    assert body == {'id': suggestion_id, 'outcome': 'dismissed'}
    session.expire_all()
    assert session.get(LinkSuggestion, suggestion_id) is None
    decision = session.execute(select(LinkSuggestionDecision)).scalars().one()
    assert decision.target_id == data['galise']
    assert decision.reason == 'not_useful'
    assert decision.user_id is not None
    assert 'Pointe de la Galise' in decision.excerpt
    # not suggested again
    runs.full_run(session, runs.State(), T0)
    assert ('add', data['galise']) not in fresh(session, data['route'])

    client.post_json(
        '/documents/link-suggestions/dismiss',
        {'id': suggestion_id},
        headers=moderator(),
        status=400,
    )


def test_name(client, session, data):  # noqa: F811
    suggested(session, data)

    client.post_json(
        '/documents/link-suggestions/name',
        {'key': 'refuge du carro', 'action': 'check'},
        headers=moderator(),
        status=200,
    )
    assert fresh(session, data['route'])[('add', data['carro'])].level == 'check'

    body = client.post_json(
        '/documents/link-suggestions/name',
        {'key': 'refuge du carro', 'action': 'block'},
        headers=moderator(),
        status=200,
    ).json
    assert body == {'key': 'refuge du carro', 'action': 'block'}
    assert ('add', data['carro']) not in fresh(session, data['route'])
    runs.full_run(session, runs.State(), T0)
    assert ('add', data['carro']) not in fresh(session, data['route'])

    client.post_json(
        '/documents/link-suggestions/name',
        {'key': 'refuge du carro', 'action': None},
        headers=moderator(),
        status=200,
    )
    assert session.get(LinkSuggestionKeyOverride, 'refuge du carro') is None
    runs.full_run(session, runs.State(), T0)
    assert ('add', data['carro']) in fresh(session, data['route'])

    client.post_json(
        '/documents/link-suggestions/name',
        {'key': 'refuge du carro', 'action': 'never'},
        headers=moderator(),
        status=422,
    )


def test_stats(client, session, data):  # noqa: F811
    # a run of the job, recorded
    runs.run(session, runs.State(), T0)
    suggestion = fresh(session, data['route'])[('add', data['galise'])]
    client.post_json(
        '/documents/link-suggestions/dismiss',
        {'id': suggestion.id},
        headers=moderator(),
        status=200,
    )

    body = client.get(
        '/documents/link-suggestions/stats', headers=moderator(), status=200
    ).json

    assert body['days'] == 90
    rule = next(r for r in body['rules'] if r['rule'] == 'assoc_full')
    assert rule['decisions']['dismissed'] == 1
    assert rule['moderators'] == 1
    assert rule['open']['high'] >= 1
    assert rule['automatic_ready'] is False
    assert body['names'][0]['key'] == 'pointe de la galise'
    assert body['runs'][0]['kind'] == 'full'
