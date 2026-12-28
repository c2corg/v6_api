"""The routes of the suggestions of internal links (moderation)."""

import time
from unittest.mock import patch

from sqlalchemy import select, update

from c2corg_api.linksuggest import runs
from c2corg_api.models.area import Area
from c2corg_api.models.area_association import AreaAssociation
from c2corg_api.models.article import Article
from c2corg_api.models.document import Document, DocumentLocale
from c2corg_api.models.document_history import DocumentVersion, HistoryMetaData
from c2corg_api.models.link_suggestion import (
    LinkSuggestion,
    LinkSuggestionDecision,
    LinkSuggestionKeyOverride,
)
from c2corg_api.models.route import Route
from c2corg_api.tests import auth_headers
from c2corg_api.tests.linksuggest.test_runs import (  # noqa: F401
    T0,
    data,
    edit_route,
    session,
)
from c2corg_api.tests.linksuggest.test_runs import suggestions as stored
from c2corg_api.views import link_suggestions as views
from c2corg_api.views.document import create_new_version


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
    assert carro['target']['waypoint_type'] == 'hut'
    assert locale['document']['waypoint_type'] is None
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


def range_of(session, title, *ids):  # noqa: F811
    area = Area(area_type='range', locales=[DocumentLocale(lang='fr', title=title)])
    session.add(area)
    session.flush()
    for document_id in ids:
        session.add(AreaAssociation(document_id=document_id, area_id=area.document_id))
    session.flush()
    return area.document_id


def test_list_by_area(client, session, data):  # noqa: F811
    suggested(session, data)
    massif = range_of(session, 'Massif du Mont-Blanc', data['route'], data['carro'])
    other = range_of(session, 'Écrins')

    body = client.get(
        '/documents/link-suggestions?doc_type=r', headers=moderator(), status=200
    ).json
    # the ranges of the texts, for the area filter (on the first page only)
    assert {'document_id': massif, 'title': 'Massif du Mont-Blanc', 'texts': 1} in (
        body['ranges']
    )
    locale = route_locale(body, data['route'])
    assert locale['document']['areas'] == [
        {'document_id': massif, 'area_type': 'range', 'title': 'Massif du Mont-Blanc'}
    ]
    carro = next(
        s for s in locale['suggestions'] if s['target']['document_id'] == data['carro']
    )
    assert carro['target']['areas'][0]['document_id'] == massif

    body = client.get(
        f'/documents/link-suggestions?area={massif}', headers=moderator(), status=200
    ).json
    assert [locale['document']['document_id'] for locale in body['locales']] == [
        data['route']
    ]
    body = client.get(
        f'/documents/link-suggestions?area={other}', headers=moderator(), status=200
    ).json
    assert body['locales'] == [] and body['total'] == 0
    body = client.get(
        '/documents/link-suggestions?offset=1', headers=moderator(), status=200
    ).json
    assert body['ranges'] is None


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

    session.expire_all()
    assert session.get(LinkSuggestion, suggestion_id) is None
    decision = session.execute(select(LinkSuggestionDecision)).scalars().one()
    assert body == {
        'id': suggestion_id,
        'outcome': 'dismissed',
        'decision': decision.id,
    }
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


def route_text(session, data):  # noqa: F811
    session.expire_all()
    locale = session.get(Route, data['route']).get_locale('fr')
    return locale.version, locale.description


def apply(client, data, version, items, status=200):  # noqa: F811
    return client.post_json(
        '/documents/link-suggestions/apply',
        {
            'document_id': data['route'],
            'lang': 'fr',
            'version': version,
            'items': items,
        },
        headers=moderator(),
        status=status,
    )


def test_apply(client, session, data):  # noqa: F811
    stored_now = suggested(session, data)
    carro = stored_now[('add', data['carro'])]
    carro_id, galise_id = carro.id, stored_now[('add', data['galise'])].id
    version, _ = route_text(session, data)

    body = apply(client, data, version, [{'id': carro_id}]).json

    new_version, text = route_text(session, data)
    link = f'[[waypoints/{data["carro"]}|Refuge du Carro]]'
    assert text.startswith(f'Monter au {link} puis gagner la Pointe de la Galise')
    assert new_version == version + 1
    assert body['version'] == new_version
    assert body['comment'] == 'Liens internes ajoutés : 1'
    assert (body['applied'], body['corrected']) == (1, 0)
    assert body['versions']['to'] > body['versions']['from']
    # one version of the locale, by the moderator, with the comment
    last = session.get(DocumentVersion, body['versions']['to'])
    assert last.lang == 'fr'
    assert session.get(HistoryMetaData, last.history_metadata_id).comment == (
        'Liens internes ajoutés : 1'
    )
    decision = session.execute(select(LinkSuggestionDecision)).scalars().one()
    assert (decision.target_id, decision.outcome) == (data['carro'], 'applied')
    assert decision.version_id == body['versions']['to']
    # the rest of the text follows the new text, up to date
    left = fresh(session, data['route'])
    assert ('add', data['carro']) not in left
    galise = left[('add', data['galise'])]
    assert text[galise.start_pos : galise.end_pos] == 'Pointe de la Galise'
    assert galise.locale_version == new_version
    returned = next(s for s in body['suggestions'] if s['id'] == galise_id)
    assert returned['stale'] is False and returned['start'] == galise.start_pos

    # the job does not suggest it again, nor sees a revert
    runs.full_run(session, runs.State(), T0)
    assert ('add', data['carro']) not in fresh(session, data['route'])


def test_apply_corrected(client, session, data):  # noqa: F811
    stored_now = suggested(session, data)
    carro = stored_now[('add', data['carro'])]
    galise = stored_now[('add', data['galise'])]
    version, text = route_text(session, data)
    start = text.index('Carro')

    body = apply(
        client,
        data,
        version,
        [
            # other words
            {'id': carro.id, 'field': 'description', 'start': start, 'end': start + 5},
            # another document
            {'id': galise.id, 'target_id': data['far']},
        ],
    ).json

    _, text = route_text(session, data)
    assert f'Refuge du [[waypoints/{data["carro"]}|Carro]]' in text
    assert f'la [[waypoints/{data["far"]}|Pointe de la Galise]]' in text
    assert (body['applied'], body['corrected']) == (0, 2)
    assert body['comment'] == 'Liens internes ajoutés : 2'
    # the target as suggested, and the one linked instead
    outcomes = {
        (d.target_id, d.corrected_target_id, d.outcome)
        for d in session.execute(select(LinkSuggestionDecision)).scalars()
    }
    assert outcomes == {
        (data['carro'], None, 'corrected'),
        (data['galise'], data['far'], 'corrected'),
    }


def test_apply_removes_every_duplicate(client, session, data):  # noqa: F811
    link = f'[[waypoints/{data["carro"]}|Carro]]'
    edit_route(
        session, data, f'Monter au {link}. Dormir au {link}. Repartir du {link}.'
    )
    remove = suggested(session, data)[('remove', data['carro'])]
    assert len(remove.mentions) == 2
    version, _ = route_text(session, data)

    body = apply(client, data, version, [{'id': remove.id}]).json

    _, text = route_text(session, data)
    assert text == f'Monter au {link}. Dormir au Carro. Repartir du Carro.'
    assert body['comment'] == 'Liens internes en double retirés : 2'


def test_apply_a_suggestion_replaced_meanwhile(client, session, data):  # noqa: F811
    stored_now = suggested(session, data)
    carro, galise = (
        stored_now[('add', data['carro'])],
        stored_now[('add', data['galise'])],
    )
    version, text = route_text(session, data)
    lock = views.lock_decisions

    def replaced(db):
        # a run replaced one of them between the check and the lock
        db.delete(db.get(LinkSuggestion, galise.id))
        db.flush()
        lock(db)

    with patch.object(views, 'lock_decisions', replaced):
        apply(client, data, version, [{'id': carro.id}, {'id': galise.id}], status=409)
    assert route_text(session, data) == (version, text)


def test_apply_drops_the_mentions_linked(client, session, data):  # noqa: F811
    edit_route(
        session,
        data,
        'Monter au Refuge du Carro puis gagner la Pointe de la Galise. '
        'Dormir au Refuge du Carro.',
    )
    stored_now = suggested(session, data)
    carro = stored_now[('add', data['carro'])]
    galise = stored_now[('add', data['galise'])]
    assert len(carro.mentions) == 1
    version, text = route_text(session, data)
    second = text.rindex('Refuge du Carro')

    # Galise linked on the second mention of Carro (a correction)
    body = apply(
        client,
        data,
        version,
        [
            {
                'id': galise.id,
                'field': 'description',
                'start': second,
                'end': second + len('Refuge du Carro'),
            }
        ],
    ).json

    left = next(s for s in body['suggestions'] if s['id'] == carro.id)
    assert left['mentions'] == [] and left['stale'] is False


def test_apply_drops_an_add_of_the_document_linked(client, session, data):  # noqa: F811
    stored_now = suggested(session, data)
    carro_id = stored_now[('add', data['carro'])].id
    galise_id = stored_now[('add', data['galise'])].id
    version, _ = route_text(session, data)

    # Galise corrected to Carro: Carro is linked, its own suggestion is done
    body = apply(
        client, data, version, [{'id': galise_id, 'target_id': data['carro']}]
    ).json

    assert carro_id not in {s['id'] for s in body['suggestions']}
    assert session.get(LinkSuggestion, carro_id) is None


def test_apply_concurrent_edit(client, session, data):  # noqa: F811
    from sqlalchemy.orm.exc import StaleDataError

    carro = suggested(session, data)[('add', data['carro'])]
    version, text = route_text(session, data)
    flush = views.DBSession.flush
    calls = []

    def saved_meanwhile(*args, **kwargs):
        # a contributor saved the text after it was read
        calls.append(1)
        if len(calls) == 1:
            raise StaleDataError('locale version')
        return flush(*args, **kwargs)

    with patch.object(views.DBSession, 'flush', saved_meanwhile):
        apply(client, data, version, [{'id': carro.id}], status=409)
    assert route_text(session, data) == (version, text)


def test_apply_refused(client, session, data):  # noqa: F811
    stored_now = suggested(session, data)
    carro = stored_now[('add', data['carro'])]
    version, text = route_text(session, data)

    # the text changed in between
    apply(client, data, version - 1, [{'id': carro.id}], status=409)
    # not a suggestion of this text
    apply(client, data, version, [{'id': 999999}], status=400)
    # words with a space at an end
    start = text.index('Monter')
    apply(
        client,
        data,
        version,
        [{'id': carro.id, 'field': 'description', 'start': start, 'end': start + 7}],
        status=409,
    )
    # words inside a link
    apply(client, data, version, [{'id': carro.id}])
    _, text = route_text(session, data)
    galise = fresh(session, data['route'])[('add', data['galise'])]
    inside = text.index('Refuge')
    apply(
        client,
        data,
        version + 1,
        [{'id': galise.id, 'field': 'description', 'start': inside, 'end': inside + 6}],
        status=409,
    )
    # only the moderators
    client.post_json(
        '/documents/link-suggestions/apply',
        {'document_id': data['route'], 'lang': 'fr', 'version': 1, 'items': []},
        headers=auth_headers(username='contributor'),
        status=403,
    )


def test_apply_retarget_to_the_document_linked(client, session, data):  # noqa: F811
    # a link to Galise, its words naming Carro
    retarget = suggested(session, data)[('add', data['carro'])]
    retarget.action, retarget.current_target_id = 'retarget', data['galise']
    session.commit()
    version, text = route_text(session, data)

    # the link as it is: nothing to write
    item = {'id': retarget.id, 'target_id': data['galise']}
    body = apply(client, data, version, [item], status=400).json
    assert 'already linked to it' in body['errors'][0]['description']
    assert route_text(session, data) == (version, text)


def undo(client, decision, version=None, status=200):
    body = {'decision': decision}
    if version is not None:
        body['version'] = version
    return client.post_json(
        '/documents/link-suggestions/undo', body, headers=moderator(), status=status
    )


def dismiss(client, suggestion_id):
    return client.post_json(
        '/documents/link-suggestions/dismiss',
        {'id': suggestion_id},
        headers=moderator(),
        status=200,
    ).json['decision']


def test_undo_dismissal(client, session, data):  # noqa: F811
    galise = suggested(session, data)[('add', data['galise'])]
    place = (galise.field, galise.start_pos, galise.end_pos, galise.mentions)
    level = galise.level
    decision = dismiss(client, galise.id)
    version, text = route_text(session, data)

    body = undo(client, decision).json

    # no version: the dismissal forgotten, the suggestion back as it was
    assert route_text(session, data) == (version, text)
    assert (body['versions'], body['comment']) == (None, None)
    assert session.get(LinkSuggestionDecision, decision) is None
    back = fresh(session, data['route'])[('add', data['galise'])]
    assert body['restored'] == back.id
    assert (back.field, back.start_pos, back.end_pos, back.mentions) == place
    assert (back.locale_version, back.level) == (version, level)
    returned = next(s for s in body['suggestions'] if s['id'] == back.id)
    assert returned['stale'] is False
    # suggested by the job again
    runs.full_run(session, runs.State(), T0)
    assert ('add', data['galise']) in fresh(session, data['route'])
    # undone already
    undo(client, decision, status=400)


def test_undo_dismissal_of_words_in_a_quote(client, session, data):  # noqa: F811
    galise = suggested(session, data)[('add', data['galise'])]
    suggestion_id, field, words = galise.id, galise.field, galise.matched
    decision_id = dismiss(client, suggestion_id)
    # dismissed under rules which read the quotes, the text the same since
    decision = session.get(LinkSuggestionDecision, decision_id)
    locale = session.get(Document, data['route']).get_locale('fr')
    text = f'> {words}\n\n{words}\n\n> {words}'
    setattr(locale, field, text)
    session.flush()
    first, last = text.index(words), text.rindex(words)
    decision.restore = {
        **decision.restore,
        'locale_version': locale.version,
        'start': first,
        'end': first + len(words),
        'mentions': [[field, last, last + len(words)]],
    }
    session.commit()

    undo(client, decision_id)

    back = fresh(session, data['route'])[('add', data['galise'])]
    assert back.start_pos == text.index(words, first + 1)
    assert back.mentions == []


def test_undo_dismissal_of_words_in_a_quote_and_another_field(
    client,
    session,  # noqa: F811
    data,  # noqa: F811
):
    galise = suggested(session, data)[('add', data['galise'])]
    suggestion_id, field, words = galise.id, galise.field, galise.matched
    other = 'gear' if field != 'gear' else 'remarks'
    decision_id = dismiss(client, suggestion_id)
    restore = session.get(LinkSuggestionDecision, decision_id).restore
    place = (len(words) + 4, 2 * len(words) + 4)

    def put_back(text):
        """The words in a quote first, and in another field."""
        decision = session.get(LinkSuggestionDecision, decision_id)
        locale = session.get(Document, data['route']).get_locale('fr')
        setattr(locale, field, text)
        setattr(locale, other, f'{"x" * (len(words) + 3)} {words}')
        session.flush()
        decision.restore = {
            **restore,
            'locale_version': locale.version,
            'start': 2,
            'end': 2 + len(words),
            'mentions': [[other, *place]],
        }
        back = views._put_back(decision, locale)
        session.flush()
        result = (back.field, back.start_pos, back.end_pos, back.mentions)
        session.delete(back)
        session.flush()
        return result

    # nowhere else in its field: in the other one
    assert put_back(f'> {words}') == (other, *place, [])
    # at the same place in both: the other one still a mention
    assert put_back(f'> {words}\n\n{words}') == (field, *place, [[other, *place]])


def test_words_at_in_a_long_quote_is_fast():
    text = '> Carro\n' * 25_000
    started = time.perf_counter()
    assert views._words_at(text, 'Carro', 0) is None
    assert views._words_at(text + '\nCarro', 'Carro', 0) == (200_001, 200_006)
    assert time.perf_counter() - started < 2


def test_undo_dismissal_after_an_apply(client, session, data):  # noqa: F811
    stored_now = suggested(session, data)
    carro_id = stored_now[('add', data['carro'])].id
    decision = dismiss(client, stored_now[('add', data['galise'])].id)
    version, _ = route_text(session, data)
    # the text written since: the place of the name moved
    apply(client, data, version, [{'id': carro_id}])
    version, text = route_text(session, data)

    body = undo(client, decision).json

    back = fresh(session, data['route'])[('add', data['galise'])]
    assert text[back.start_pos : back.end_pos] == 'Pointe de la Galise'
    assert back.locale_version == version and body['restored'] == back.id
    # applied at once
    apply(client, data, version, [{'id': back.id}])
    assert f'[[waypoints/{data["galise"]}|' in route_text(session, data)[1]


def test_undo_apply(client, session, data):  # noqa: F811
    stored_now = suggested(session, data)
    carro, galise = (
        stored_now[('add', data['carro'])],
        stored_now[('add', data['galise'])],
    )
    carro_id, galise_id = carro.id, galise.id
    version, before = route_text(session, data)
    applied = apply(client, data, version, [{'id': carro_id}, {'id': galise_id}]).json
    decisions = {d['suggestion']: d['decision'] for d in applied['decisions']}

    body = undo(client, decisions[carro_id], applied['version']).json

    # a new version, without the link to Carro; the one to Galise kept
    new_version, text = route_text(session, data)
    assert new_version == applied['version'] + 1 == body['version']
    assert 'Monter au Refuge du Carro puis' in text
    assert f'[[waypoints/{data["galise"]}|Pointe de la Galise]]' in text
    assert body['comment'] == 'Liens internes annulés : 1'
    last = session.get(DocumentVersion, body['versions']['to'])
    assert session.get(HistoryMetaData, last.history_metadata_id).comment == (
        'Liens internes annulés : 1'
    )
    assert session.get(LinkSuggestionDecision, decisions[carro_id]) is None
    assert session.get(LinkSuggestionDecision, decisions[galise_id]) is not None
    # the suggestion back, up to date
    back = fresh(session, data['route'])[('add', data['carro'])]
    assert body['restored'] == back.id
    assert text[back.start_pos : back.end_pos] == 'Refuge du Carro'
    assert back.locale_version == new_version
    # the other link undone too: the text as before
    undo(client, decisions[galise_id], new_version)
    assert route_text(session, data)[1] == before
    # the job sees no revert: suggested again
    runs.full_run(session, runs.State(), T0)
    assert {('add', data['carro']), ('add', data['galise'])} <= set(
        fresh(session, data['route'])
    )


def test_undo_retarget(client, session, data):  # noqa: F811
    link = f'[[waypoints/{data["galise"]}|Refuge du Carro]]'
    version = edit_route(session, data, f'Monter au {link}.')
    suggested(session, data)
    # the words name Carro (as the job would find them)
    retarget = LinkSuggestion(
        document_id=data['route'],
        lang='fr',
        locale_version=version,
        action='retarget',
        field='description',
        start_pos=10,
        end_pos=10 + len(link),
        matched='Refuge du Carro',
        key='refuge du carro',
        target_id=data['carro'],
        current_target_id=data['galise'],
        rule='retarget',
        level='check',
        capitalized=True,
    )
    session.add(retarget)
    session.commit()
    version, _ = route_text(session, data)
    applied = apply(client, data, version, [{'id': retarget.id}]).json
    assert (
        f'[[waypoints/{data["carro"]}|Refuge du Carro]]' in route_text(session, data)[1]
    )

    undo(client, applied['decisions'][0]['decision'], applied['version'])

    assert route_text(session, data)[1] == f'Monter au {link}.'
    back = fresh(session, data['route'])[('retarget', data['carro'])]
    assert (back.start_pos, back.end_pos) == (10, 10 + len(link))


def test_undo_retarget_of_a_link_written_twice(client, session, data):  # noqa: F811
    link = f'[[waypoints/{data["galise"]}|Refuge du Carro]]'
    text = f'Monter au {link}, puis au {link}.'
    version = edit_route(session, data, text)
    suggested(session, data)
    second = text.rindex(link)
    retarget = LinkSuggestion(
        document_id=data['route'],
        lang='fr',
        locale_version=version,
        action='retarget',
        field='description',
        start_pos=second,
        end_pos=second + len(link),
        matched='Refuge du Carro',
        key='refuge du carro',
        target_id=data['carro'],
        current_target_id=data['galise'],
        rule='retarget',
        level='check',
        capitalized=True,
    )
    session.add(retarget)
    session.commit()
    version, _ = route_text(session, data)
    applied = apply(client, data, version, [{'id': retarget.id}]).json

    undo(client, applied['decisions'][0]['decision'], applied['version'])

    # back on the link it was about, not the first one of the same words
    assert route_text(session, data)[1] == text
    back = fresh(session, data['route'])[('retarget', data['carro'])]
    assert (back.start_pos, back.end_pos) == (second, second + len(link))


def _retarget(session, data, version, start, link):  # noqa: F811
    retarget = LinkSuggestion(
        document_id=data['route'],
        lang='fr',
        locale_version=version,
        action='retarget',
        field='description',
        start_pos=start,
        end_pos=start + len(link),
        matched='Refuge du Carro',
        key='refuge du carro',
        target_id=data['carro'],
        current_target_id=data['galise'],
        rule='retarget',
        level='check',
        capitalized=True,
    )
    session.add(retarget)
    session.commit()
    return retarget


def test_undo_retarget_keeps_the_link_as_it_was(client, session, data):  # noqa: F811
    link = f'[[waypoints/{data["galise"]}/fr#acces|Refuge du Carro]]'
    version = edit_route(session, data, f'Monter au {link}.')
    suggested(session, data)
    retarget = _retarget(session, data, version, 10, link)
    version, _ = route_text(session, data)
    applied = apply(client, data, version, [{'id': retarget.id}]).json

    undo(client, applied['decisions'][0]['decision'], applied['version'])

    # its language and section back, not only the document
    assert route_text(session, data)[1] == f'Monter au {link}.'


def test_undo_retarget_drops_an_add_of_the_document_linked_again(client, session, data):  # noqa: F811
    link = f'[[waypoints/{data["galise"]}|Refuge du Carro]]'
    version = edit_route(session, data, f'Monter au {link}. Vue sur la Galise.')
    suggested(session, data)
    retarget = _retarget(session, data, version, 10, link)
    version, _ = route_text(session, data)
    applied = apply(client, data, version, [{'id': retarget.id}]).json
    # Galise linked nowhere since: a run suggests it at its other mention
    _, text = route_text(session, data)
    start = text.index('Galise.')
    session.add(
        LinkSuggestion(
            document_id=data['route'],
            lang='fr',
            locale_version=applied['version'],
            action='add',
            field='description',
            start_pos=start,
            end_pos=start + len('Galise'),
            matched='Galise',
            key='galise',
            target_id=data['galise'],
            rule='assoc_full',
            level='check',
            capitalized=True,
        )
    )
    session.commit()

    undo(client, applied['decisions'][0]['decision'], applied['version'])

    # linked again by the undo: not to be linked twice
    assert ('add', data['galise']) not in fresh(session, data['route'])


def test_undo_retarget_drops_an_older_add(client, session, data):  # noqa: F811
    link = f'[[waypoints/{data["galise"]}|Refuge du Carro]]'
    version = edit_route(session, data, f'Monter au {link}. Vue sur la Galise.')
    suggested(session, data)
    retarget = _retarget(session, data, version, 10, link)
    version, _ = route_text(session, data)
    applied = apply(client, data, version, [{'id': retarget.id}]).json
    # an add of Galise left from an older version (a text edited since)
    _, text = route_text(session, data)
    start = text.index('Galise.')
    session.add(
        LinkSuggestion(
            document_id=data['route'],
            lang='fr',
            locale_version=version,
            action='add',
            field='description',
            start_pos=start,
            end_pos=start + len('Galise'),
            matched='Galise',
            key='galise',
            target_id=data['galise'],
            rule='assoc_full',
            level='check',
            capitalized=True,
        )
    )
    session.commit()

    undo(client, applied['decisions'][0]['decision'], applied['version'])

    # linked again by the undo: not to be linked twice
    assert ('add', data['galise']) not in fresh(session, data['route'])


def test_undo_retarget_dismissed_not_in_code(client, session, data):  # noqa: F811
    link = f'[[waypoints/{data["galise"]}|Refuge du Carro]]'
    version = edit_route(session, data, f'Monter au {link}.')
    suggested(session, data)
    decision = dismiss(client, _retarget(session, data, version, 10, link).id)
    # a copy in code now nearer the place it had
    text = f'Monter au `{link}`, puis plus loin au {link}.'
    edit_route(session, data, text)
    session.commit()

    undo(client, decision)

    back = fresh(session, data['route'])[('retarget', data['carro'])]
    assert back.start_pos == text.rindex(link)


def test_undo_refused_on_a_merged_document(client, session, data):  # noqa: F811
    galise = suggested(session, data)[('add', data['galise'])]
    decision = dismiss(client, galise.id)
    session.get(Route, data['route']).redirects_to = data['personal']
    session.commit()

    undo(client, decision, status=409)

    # kept: nothing written to the document merged
    assert session.get(LinkSuggestionDecision, decision) is not None


def set_name(client, key, action):
    client.post_json(
        '/documents/link-suggestions/name',
        {'key': key, 'action': action},
        headers=moderator(),
        status=200,
    )


def test_undo_dismissal_on_another_locale(client, session, data):  # noqa: F811
    carro = suggested(session, data)[('add', data['carro'])]
    start = carro.start_pos
    decision_id = dismiss(client, carro.id)
    # deleted and written again since, at the same version: words elsewhere
    _, text = route_text(session, data)
    locale_id = session.get(Route, data['route']).get_locale('fr').id
    session.execute(
        update(DocumentLocale)
        .where(DocumentLocale.id == locale_id)
        .values(description=f'Au départ. {text}')
    )
    decision = session.get(LinkSuggestionDecision, decision_id)
    decision.restore = {**decision.restore, 'locale': locale_id + 1}
    session.commit()
    session.expire_all()

    restored = undo(client, decision_id).json['restored']

    found = fresh(session, data['route'])[('add', data['carro'])]
    assert found.id == restored
    assert found.start_pos == start + len('Au départ. ')


def test_undo_dismissal_follows_the_name_as_set_now(client, session, data):  # noqa: F811
    stored_now = suggested(session, data)
    carro, galise = (
        stored_now[('add', data['carro'])],
        stored_now[('add', data['galise'])],
    )
    carro_key, galise_key = carro.key, galise.key
    assert (carro.level, galise.level) == ('high', 'high')
    carro_decision = dismiss(client, carro.id)
    galise_decision = dismiss(client, galise.id)
    # set aside, and lowered, by a moderator since
    set_name(client, carro_key, 'block')
    set_name(client, galise_key, 'check')

    assert undo(client, carro_decision).json['restored'] is None
    body = undo(client, galise_decision).json

    restored = fresh(session, data['route'])
    assert ('add', data['carro']) not in restored
    assert restored[('add', data['galise'])].id == body['restored']
    assert restored[('add', data['galise'])].level == 'check'


def test_undo_dismissal_of_a_document_merged_since(client, session, data):  # noqa: F811
    carro = suggested(session, data)[('add', data['carro'])]
    decision = dismiss(client, carro.id)
    # merged into another waypoint since
    session.get(Document, data['carro']).redirects_to = data['galise']
    session.commit()

    assert undo(client, decision).json['restored'] is None
    assert ('add', data['carro']) not in fresh(session, data['route'])


def test_undo_dismissal_of_a_duplicate_article(client, session, data):  # noqa: F811
    article = Article(
        categories=['mountain_environment'],
        activities=['skitouring'],
        article_type='collab',
        locales=[DocumentLocale(lang='fr', title='Neige', description='Neige.')],
    )
    session.add(article)
    session.flush()
    create_new_version(article, data['user_id'])
    session.commit()
    link = f'[[articles/{article.document_id}|neige]]'
    edit_route(session, data, f'Voir la {link}. Encore la {link}.')
    remove = suggested(session, data)[('remove', article.document_id)]
    decision = dismiss(client, remove.id)

    restored = undo(client, decision).json['restored']

    assert fresh(session, data['route'])[('remove', article.document_id)].id == restored


def test_apply_a_suggestion_to_a_document_merged_since(client, session, data):  # noqa: F811
    carro = suggested(session, data)[('add', data['carro'])]
    carro_id = carro.id
    version, text = route_text(session, data)
    session.get(Document, data['carro']).redirects_to = data['galise']
    session.commit()

    apply(client, data, version, [{'id': carro_id}], status=400)

    assert route_text(session, data) == (version, text)


def test_plain_links_not_in_code():
    link = '[[waypoints/1|Refuge du Carro]]'
    text = f'Monter au {link}. `{link}`'

    assert [m.start() for m in views._plain_links(text)] == [text.index(link)]


def test_undo_apply_refused_after_an_edit(client, session, data):  # noqa: F811
    carro = suggested(session, data)[('add', data['carro'])]
    carro_id = carro.id
    version, _ = route_text(session, data)
    applied = apply(client, data, version, [{'id': carro_id}]).json
    decision = applied['decisions'][0]['decision']
    # a contributor writes the link again elsewhere, the moderator's removed
    _, text = route_text(session, data)
    link = f'[[waypoints/{data["carro"]}|Refuge du Carro]]'
    edit_route(
        session, data, f'Partir du {link}. ' + text.replace(link, 'Refuge du Carro')
    )
    session.commit()
    version, text = route_text(session, data)

    undo(client, decision, version, status=409)

    assert route_text(session, data) == (version, text)


def test_undo_apply_refused_on_another_locale(client, session, data):  # noqa: F811
    carro_id = suggested(session, data)[('add', data['carro'])].id
    version, _ = route_text(session, data)
    applied = apply(client, data, version, [{'id': carro_id}]).json
    decision_id = applied['decisions'][0]['decision']
    # deleted and written again since: a new locale, its versions from 1
    decision = session.get(LinkSuggestionDecision, decision_id)
    decision.restore = {**decision.restore, 'locale': decision.restore['locale'] + 1}
    session.commit()
    version, text = route_text(session, data)

    undo(client, decision_id, version, status=409)

    assert route_text(session, data) == (version, text)


def test_undo_apply_refused_after_its_link_removed(client, session, data):  # noqa: F811
    galise = f'[[waypoints/{data["carro"]}|Pointe de la Galise]]'
    _, text = route_text(session, data)
    edit_route(session, data, f'Voir {galise}. {text}')
    session.commit()
    galise_id = suggested(session, data)[('add', data['galise'])].id
    version, _ = route_text(session, data)
    # corrected: the document linked before, at the same words
    item = {'id': galise_id, 'target_id': data['carro']}
    decision = apply(client, data, version, [item]).json['decisions'][0]['decision']
    # the link written removed as a duplicate, by another apply
    remove_id = suggested(session, data)[('remove', data['carro'])].id
    version, _ = route_text(session, data)
    apply(client, data, version, [{'id': remove_id}])
    version, text = route_text(session, data)
    assert text.count(galise) == 1

    # the link left is the contributor's
    undo(client, decision, version, status=409)

    assert route_text(session, data) == (version, text)


def test_undo_apply_after_other_applies(client, session, data):  # noqa: F811
    stored_now = suggested(session, data)
    carro_id = stored_now[('add', data['carro'])].id
    galise_id = stored_now[('add', data['galise'])].id
    version, _ = route_text(session, data)
    carro = apply(client, data, version, [{'id': carro_id}]).json
    version, _ = route_text(session, data)
    galise = apply(client, data, version, [{'id': galise_id}]).json

    # the first apply, under the second; then the second, after an undo
    version, _ = route_text(session, data)
    undo(client, carro['decisions'][0]['decision'], version)
    version, _ = route_text(session, data)
    undo(client, galise['decisions'][0]['decision'], version)

    _, text = route_text(session, data)
    assert '[[' not in text


def test_words_at_in_plain_text_only():
    text = (
        'Le [Refuge du Carro](https://example.org), `Refuge du Carro`, Refuge du Carro'
    )
    assert views._words_at(text, 'Refuge du Carro', 0) == (
        text.rindex('Refuge du Carro'),
        len(text),
    )
    assert (
        views._words_at('[[waypoints/1|Refuge du Carro]]', 'Refuge du Carro', 0) is None
    )


def test_undo_refused(client, session, data):  # noqa: F811
    stored_now = suggested(session, data)
    carro, galise = (
        stored_now[('add', data['carro'])],
        stored_now[('add', data['galise'])],
    )
    version, _ = route_text(session, data)
    applied = apply(client, data, version, [{'id': carro.id}]).json
    decision = applied['decisions'][0]['decision']

    # the version of the text is needed, and must be the one now
    undo(client, decision, status=400)
    undo(client, decision, applied['version'] - 1, status=409)
    # the text changed since, by a contributor
    edit_route(session, data, route_text(session, data)[1] + ' Bonne course.')
    session.commit()
    undo(client, decision, applied['version'], status=409)
    # the link changed: undone from the history only
    new_version = edit_route(session, data, 'Monter au Refuge du Carro.')
    session.commit()
    undo(client, decision, new_version, status=409)
    assert route_text(session, data) == (new_version, 'Monter au Refuge du Carro.')

    # not a decision of the moderator
    other = dismiss(client, galise.id)
    moderator = session.get(LinkSuggestionDecision, other).user_id
    session.get(LinkSuggestionDecision, other).user_id = data['user_id']
    session.commit()
    undo(client, other, status=400)
    # a decision recorded before restore: the moderator's, nothing to undo with
    session.get(LinkSuggestionDecision, other).user_id = moderator
    session.get(LinkSuggestionDecision, other).restore = None
    session.commit()
    undo(client, other, status=400)
    # only the moderators
    client.post_json(
        '/documents/link-suggestions/undo',
        {'decision': decision},
        headers=auth_headers(username='contributor'),
        status=403,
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
    # the level applied, stored for the next run
    assert runs.read_key_levels(session) == {'refuge du carro': 'check'}

    body = client.post_json(
        '/documents/link-suggestions/name',
        {'key': 'refuge du carro', 'action': 'block'},
        headers=moderator(),
        status=200,
    ).json
    assert body == {'key': 'refuge du carro', 'action': 'block'}
    assert ('add', data['carro']) not in fresh(session, data['route'])
    assert runs.read_key_levels(session) == {'refuge du carro': 'block'}
    # to check while set aside: still set aside for the next run (none left)
    client.post_json(
        '/documents/link-suggestions/name',
        {'key': 'refuge du carro', 'action': 'check'},
        headers=moderator(),
        status=200,
    )
    assert runs.read_key_levels(session) == {'refuge du carro': 'block'}
    client.post_json(
        '/documents/link-suggestions/name',
        {'key': 'refuge du carro', 'action': 'block'},
        headers=moderator(),
        status=200,
    )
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
