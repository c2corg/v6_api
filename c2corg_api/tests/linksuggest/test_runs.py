"""The runs of the job on the test database: full, incremental, feedback."""

import multiprocessing.connection
import os
import re
import signal
import struct
import subprocess  # nosec B404: a fixed command, in a test
import sys
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from c2corg_api.jobs import link_suggestions as job
from c2corg_api.linksuggest import runs
from c2corg_api.models import DBSession
from c2corg_api.models.article import Article
from c2corg_api.models.association import Association
from c2corg_api.models.document import (
    Document,
    DocumentGeometry,
    DocumentLocale,
    UpdateType,
)
from c2corg_api.models.link_suggestion import (
    APPLIED,
    CORRECTED,
    DISMISSED,
    FULL,
    INCREMENTAL,
    LINKED_BY_CONTRIBUTOR,
    LinkSuggestion,
    LinkSuggestionDecision,
    LinkSuggestionKeyOverride,
    LinkSuggestionLocale,
    LinkSuggestionRun,
    LinkSuggestionTarget,
)
from c2corg_api.models.route import Route, RouteLocale
from c2corg_api.models.waypoint import Waypoint, WaypointLocale
from c2corg_api.views.document import create_new_version, update_version

T0 = datetime.now(UTC) - timedelta(hours=1)
T1 = datetime.now(UTC) + timedelta(minutes=1)

# far from the other test documents (Web Mercator, metres)
X, Y = 780000, 5730000


@pytest.fixture
def session(db_connection):
    """DBSession, bound to the test's transaction (its commits: savepoints)."""
    return DBSession


def point(dx_km=0):
    return DocumentGeometry(geom=f'SRID=3857;POINT({X + dx_km * 1000} {Y})')


def waypoint(session, user_id, title, waypoint_type, dx_km):
    wp = Waypoint(
        waypoint_type=waypoint_type,
        elevation=2000,
        geometry=point(dx_km),
        locales=[WaypointLocale(lang='fr', title=title)],
    )
    session.add(wp)
    session.flush()
    create_new_version(wp, user_id)
    return wp


@pytest.fixture
def data(session, user_ids):
    user_id = user_ids['contributor']
    galise = waypoint(session, user_id, 'Pointe de la Galise', 'summit', 0)
    carro = waypoint(session, user_id, 'Refuge du Carro', 'hut', 2)
    far = waypoint(session, user_id, 'Aiguille Percée', 'summit', 100)
    route = Route(
        activities=['skitouring'],
        main_waypoint_id=galise.document_id,
        geometry=point(1),
        locales=[
            RouteLocale(
                lang='fr',
                title='Face N',
                title_prefix='Pointe de la Galise',
                description=(
                    'Monter au Refuge du Carro puis gagner la Pointe de la '
                    "Galise. Rien à voir avec l'Aiguille Percée."
                ),
            )
        ],
    )
    session.add(route)
    session.flush()
    create_new_version(route, user_id)
    for wp in (galise, carro):
        session.add(
            Association(
                parent_document_id=wp.document_id,
                parent_document_type='w',
                child_document_id=route.document_id,
                child_document_type='r',
            )
        )
    personal = Article(
        categories=['mountain_environment'],
        activities=['skitouring'],
        article_type='personal',
        locales=[
            DocumentLocale(
                lang='fr', title='Mon week-end', description='Au Refuge du Carro.'
            )
        ],
    )
    session.add(personal)
    session.flush()
    create_new_version(personal, user_id)
    session.flush()
    return {
        'galise': galise.document_id,
        'carro': carro.document_id,
        'far': far.document_id,
        'route': route.document_id,
        'personal': personal.document_id,
        'user_id': user_id,
    }


def suggestions(session, doc_id):
    """The suggestions by action and target: the main one of each."""
    return {(s.action, s.target_id): s for s in mentions(session, doc_id) if s.main}


def mentions(session, doc_id):
    """All the suggestions, in the order of the text."""
    return (
        session.execute(
            select(LinkSuggestion)
            .where(LinkSuggestion.document_id == doc_id)
            .order_by(LinkSuggestion.field, LinkSuggestion.start_pos)
        )
        .scalars()
        .all()
    )


def decisions(session, doc_id):
    return session.execute(
        select(LinkSuggestionDecision.target_id, LinkSuggestionDecision.outcome).where(
            LinkSuggestionDecision.document_id == doc_id
        )
    ).all()


def edit_route(session, data, description):
    route = session.get(Route, data['route'])
    locale = route.locales[0]
    locale.description = description
    update_version(route, data['user_id'], 'text', [UpdateType.LANG], ['fr'])
    session.flush()
    return locale.version


def test_full_run(session, data):
    state = runs.State()
    counts = runs.full_run(session, state, T0)

    found = suggestions(session, data['route'])
    assert set(found) == {('add', data['carro']), ('add', data['galise'])}
    carro = found[('add', data['carro'])]
    assert carro.matched == 'Refuge du Carro'
    assert carro.rule == 'assoc_full'
    assert carro.level == 'high'
    assert carro.associated
    # not the personal article
    assert suggestions(session, data['personal']) == {}
    assert session.get(LinkSuggestionLocale, (data['personal'], 'fr')) is None
    assert session.get(LinkSuggestionLocale, (data['route'], 'fr')) is not None
    assert session.get(LinkSuggestionTarget, data['far']) is not None
    assert counts.locales >= 1
    assert counts.added >= 2
    assert state.since == T0


@pytest.mark.parametrize('waypoint_type', ['virtual', 'local_product'])
def test_waypoint_never_targeted_not_suggested(session, data, waypoint_type):
    never = waypoint(session, data['user_id'], 'Aiguille Percée', waypoint_type, 1)
    runs.full_run(session, runs.State(), T0)
    # named in the text, near the route: a target, were it not of that type;
    # nor is the name given to its namesake, far
    found = suggestions(session, data['route'])
    assert ('add', never.document_id) not in found
    assert ('add', data['far']) not in found


def test_climbing_site_rule_of_its_own(session, data):
    site = waypoint(session, data['user_id'], 'Aiguille Percée', 'climbing_outdoor', 1)
    runs.full_run(session, runs.State(), T0)
    # named after the place near it, which the text mostly means: to check
    found = suggestions(session, data['route'])[('add', site.document_id)]
    assert found.rule == 'climbing_site'
    assert found.level == 'check'


def test_link_to_virtual_waypoint_not_retargeted(session, data):
    virtual = waypoint(session, data['user_id'], 'Aiguille Percée', 'virtual', 1)
    waypoint(session, data['user_id'], 'Aiguille Percée', 'summit', 3)
    link = f'waypoints/{virtual.document_id}'
    # two links to the virtual waypoint, worded differently: the words of the
    # first name it, not its namesake near
    edit_route(
        session,
        data,
        f"Voir [[{link}|Aiguille Percée]], puis [[{link}|l'arche]].",
    )
    runs.full_run(session, runs.State(), T0)
    assert not [a for a, _ in suggestions(session, data['route']) if a == 'retarget']


@pytest.mark.parametrize('waypoint_type', ['virtual', 'local_product'])
def test_link_not_retargeted_to_waypoint_never_targeted(session, data, waypoint_type):
    virtual = waypoint(session, data['user_id'], 'Aiguille Percée', waypoint_type, 1)
    link = f'waypoints/{data["galise"]}'
    edit_route(
        session,
        data,
        f'Voir [[{link}|Pointe de la Galise]], puis [[{link}|Aiguille Percée]].',
    )
    runs.full_run(session, runs.State(), T0)
    assert ('retarget', virtual.document_id) not in suggestions(session, data['route'])


@pytest.mark.parametrize('waypoint_type', ['virtual', 'local_product'])
def test_link_not_moved_past_waypoint_never_targeted(session, data, waypoint_type):
    waypoint(session, data['user_id'], 'Aiguille Percée', waypoint_type, 1)
    summit = waypoint(session, data['user_id'], 'Aiguille Percée', 'summit', 3)
    link = f'waypoints/{data["galise"]}'
    # the words name first the waypoint never linked: not moved to its
    # namesake, farther
    edit_route(
        session,
        data,
        f'Voir [[{link}|Pointe de la Galise]], puis [[{link}|Aiguille Percée]].',
    )
    runs.full_run(session, runs.State(), T0)
    found = suggestions(session, data['route'])
    assert ('retarget', summit.document_id) not in found


def test_incremental_linked_by_contributor(session, data):
    state = runs.State()
    runs.full_run(session, state, T0)
    version = edit_route(
        session,
        data,
        f'Monter au [[waypoints/{data["carro"]}|Refuge du Carro]] puis gagner '
        'la Pointe de la Galise.',
    )

    runs.incremental_run(session, state, T1)

    found = suggestions(session, data['route'])
    assert set(found) == {('add', data['galise'])}
    assert found[('add', data['galise'])].locale_version == version
    assert decisions(session, data['route']) == [(data['carro'], LINKED_BY_CONTRIBUTOR)]


def test_mentions_of_a_document_linked(session, data):
    state = runs.State()
    edit_route(session, data, 'Monter au Refuge du Carro. Dormir au Refuge du Carro.')
    runs.full_run(session, state, T0)
    found = mentions(session, data['route'])
    assert [(s.target_id, s.linked, s.main) for s in found] == [
        (data['carro'], False, True),
        (data['carro'], False, False),
    ]
    link = f'[[waypoints/{data["carro"]}|Refuge du Carro]]'
    edit_route(session, data, f'Monter au {link}. Dormir au Refuge du Carro.')
    runs.incremental_run(session, state, T1)
    # linked by a contributor: once, whatever its mentions; the other is left
    linked = (data['carro'], LINKED_BY_CONTRIBUTOR)
    assert decisions(session, data['route']).count(linked) == 1
    (left,) = mentions(session, data['route'])
    assert left.linked and left.main

    # another edit: linked already, nothing new
    edit_route(session, data, f'Aller au {link}. Dormir au Refuge du Carro.')
    runs.incremental_run(session, state, T1 + timedelta(minutes=10))
    assert decisions(session, data['route']).count(linked) == 1


def test_applied_at_a_mention_the_others_left(session, data):
    """A link applied still there: the other mentions are no revert of it."""
    state = runs.State()
    runs.full_run(session, state, T0)
    applied = [
        LinkSuggestionDecision(
            document_id=data['route'],
            lang='fr',
            action='add',
            target_id=data['carro'],
            key='refuge du carro',
            rule='assoc_full',
            level='high',
            matched='Refuge du Carro',
            outcome=APPLIED,
        )
        for _ in range(2)
    ]
    session.add_all(applied)
    session.commit()
    link = f'[[waypoints/{data["carro"]}|Refuge du Carro]]'
    edit_route(session, data, f'Monter au {link}. Dormir au Refuge du Carro.')
    runs.incremental_run(session, state, T1)
    assert len(mentions(session, data['route'])) == 1
    assert [d.reverted_at for d in applied] == [None, None]

    # linked nowhere any more: both reverted
    edit_route(session, data, 'Monter au Refuge du Carro.')
    later = T1 + timedelta(minutes=10)
    runs.incremental_run(session, state, later)
    assert mentions(session, data['route']) == []
    for decision in applied:
        session.refresh(decision)
        assert decision.reverted_at == later


def test_dismissed_not_suggested_again(session, data):
    state = runs.State()
    runs.full_run(session, state, T0)
    session.add(
        LinkSuggestionDecision(
            document_id=data['route'],
            lang='fr',
            action='add',
            target_id=data['galise'],
            key='pointe de la galise',
            rule='assoc_full',
            level='high',
            matched='Pointe de la Galise',
            outcome=DISMISSED,
        )
    )
    session.commit()

    runs.incremental_run(session, state, T1)

    assert set(suggestions(session, data['route'])) == {('add', data['carro'])}


def test_applied_then_unlinked_is_reverted(session, data):
    state = runs.State()
    runs.full_run(session, state, T0)
    applied = LinkSuggestionDecision(
        document_id=data['route'],
        lang='fr',
        action='add',
        target_id=data['carro'],
        key='refuge du carro',
        rule='assoc_full',
        level='high',
        matched='Refuge du Carro',
        outcome=APPLIED,
    )
    session.add(applied)
    session.commit()
    # the text still names it without a link: the link was removed
    edit_route(session, data, 'Monter au Refuge du Carro, puis la Pointe de la Galise.')

    runs.incremental_run(session, state, T1)

    assert set(suggestions(session, data['route'])) == {('add', data['galise'])}
    session.refresh(applied)
    assert applied.reverted_at == T1


def correction(data, reverted_at=None):
    """Galise suggested, Carro linked instead on the same words."""
    return LinkSuggestionDecision(
        document_id=data['route'],
        lang='fr',
        action='add',
        target_id=data['galise'],
        corrected_target_id=data['carro'],
        key='pointe de la galise',
        rule='assoc_full',
        level='high',
        matched='Pointe de la Galise',
        outcome=CORRECTED,
        reverted_at=reverted_at,
    )


def test_corrected_then_undone_is_reverted(session, data):
    """The words of a correction may not name the document linked instead."""
    state = runs.State()
    runs.full_run(session, state, T0)
    corrected = correction(data)
    session.add(corrected)
    session.commit()
    edit_route(
        session, data, f'Gagner la [[waypoints/{data["carro"]}|Pointe de la Galise]].'
    )
    runs.incremental_run(session, state, T1)
    session.refresh(corrected)
    assert corrected.reverted_at is None

    # undone from the history: the words again, no link
    edit_route(session, data, 'Gagner la Pointe de la Galise.')
    runs.incremental_run(session, state, T1 + timedelta(minutes=10))

    session.refresh(corrected)
    assert corrected.reverted_at == T1 + timedelta(minutes=10)
    # not this one here, a moderator said
    assert ('add', data['galise']) not in suggestions(session, data['route'])


def test_corrected_to_two_documents_then_undone(session, data):
    """Each correction of a pair is reverted, whatever the order read."""
    state = runs.State()
    runs.full_run(session, state, T0)
    first, second = correction(data), correction(data)
    second.corrected_target_id = data['far']
    session.add_all([first, second])
    session.commit()

    edit_route(session, data, 'Gagner la Pointe de la Galise.')
    runs.incremental_run(session, state, T1)

    for corrected in (first, second):
        session.refresh(corrected)
        assert corrected.reverted_at == T1


def test_applied_then_another_mention_dismissed_is_reverted(session, data):
    state = runs.State()
    runs.full_run(session, state, T0)
    found = {}
    for outcome in ('applied', 'dismissed'):
        found[outcome] = correction(data)
        found[outcome].outcome = outcome
        found[outcome].corrected_target_id = None
    session.add_all(found.values())
    session.commit()

    # linked nowhere any more
    edit_route(session, data, 'Gagner la Pointe de la Galise.')
    runs.incremental_run(session, state, T1)

    session.refresh(found['applied'])
    assert found['applied'].reverted_at == T1
    # still dismissed
    assert ('add', data['galise']) not in suggestions(session, data['route'])


def test_feedback_per_name(session, data):
    def decision(doc_id, target_id, outcome):
        return LinkSuggestionDecision(
            document_id=doc_id,
            lang='fr',
            action='add',
            target_id=target_id,
            key='refuge du carro',
            rule='assoc_full',
            level='high',
            matched='Refuge du Carro',
            outcome=outcome,
        )

    # the name dismissed in other documents (distinct pairs)
    pairs = [
        (data['far'], data['galise']),
        (data['far'], data['carro']),
        (data['personal'], data['galise']),
        (data['personal'], data['carro']),
    ]
    for doc_id, target_id in pairs:
        session.add(decision(doc_id, target_id, DISMISSED))
    session.flush()
    # 4 decisions: too few to tell
    assert runs.read_feedback(session).key_levels == {}
    session.add(decision(data['galise'], data['carro'], APPLIED))
    session.add(decision(data['carro'], data['galise'], APPLIED))
    session.flush()
    # 6 decisions, 4 dismissed: down to check
    assert runs.read_feedback(session).key_levels == {'refuge du carro': 'check'}

    runs.full_run(session, runs.State(), T0)
    assert suggestions(session, data['route'])[('add', data['carro'])].level == 'check'

    # several mentions linked in a text: one opinion on the name
    for _ in range(5):
        session.add(decision(data['galise'], data['carro'], APPLIED))
    session.flush()
    assert runs.read_feedback(session).key_levels == {'refuge du carro': 'check'}


def test_new_target_found_in_the_texts(session, data):
    state = runs.State()
    runs.full_run(session, state, T0)
    edit_route(
        session,
        data,
        'Monter au Refuge du Carro puis gagner la Pointe de la Galise par le '
        'Col de la Lose.',
    )
    runs.incremental_run(session, state, T0 + timedelta(minutes=10))
    assert len(suggestions(session, data['route'])) == 2

    col = waypoint(session, data['user_id'], 'Col de la Lose', 'pass', 1)
    session.flush()
    assert runs.documents_naming(session, {'lose'}) >= {data['route']}

    runs.incremental_run(session, state, T1)

    found = suggestions(session, data['route'])
    assert ('add', col.document_id) in found
    assert found[('add', col.document_id)].rule == 'near_full'
    assert session.get(LinkSuggestionTarget, col.document_id) is not None


def test_moved_target_found_in_the_texts(session, data, monkeypatch):
    state = runs.State()
    runs.full_run(session, state, T0)
    assert ('add', data['far']) not in suggestions(session, data['route'])

    # moved near the route: no edit of the route, its text names the waypoint
    far = session.get(Waypoint, data['far'])
    far.geometry.geom = f'SRID=3857;POINT({X + 1000} {Y})'
    update_version(far, data['user_id'], 'moved', [UpdateType.GEOM], [])
    session.flush()
    # the waypoint the one document edited since (the route is not)
    monkeypatch.setattr(runs, 'edited_since', lambda *_: {data['far']})
    runs.incremental_run(session, state, T1)

    assert ('add', data['far']) in suggestions(session, data['route'])


def test_search_words_of_the_spellings_matched():
    target = SimpleNamespace(titles={'de': 'Riedbergerhorn'})
    assert runs.search_words(target) == {'riedbergerhorn', 'riedberger'}


def test_search_words_of_the_name_without_its_qualifier():
    target = SimpleNamespace(titles={'fr': 'Aiguille Percée (Tarentaise)'})
    assert runs.search_words(target) >= {'aiguille', 'tarentaise'}


def test_documents_edited_read_once(session, data, monkeypatch):
    """A second read could see a move the signatures were not compared with."""
    state = runs.State()
    runs.full_run(session, state, T0)
    reads = []
    iter_targets = runs.load.iter_targets
    monkeypatch.setattr(
        runs.load,
        'iter_targets',
        lambda conn, ids=None: reads.append(set(ids)) or iter_targets(conn, ids),
    )
    monkeypatch.setattr(runs, 'edited_since', lambda *_: {data['far'], data['route']})
    runs.incremental_run(session, state, T1)
    # compared with the signatures stored (the batches read the targets they
    # name afterwards)
    assert reads[0] == {data['far'], data['route']}


def test_target_merged_after_the_names_loaded(session, data):
    """The names keep it until the next run: the batches go on without it."""
    state = runs.State()
    runs.full_run(session, state, T0)
    session.execute(
        Document.__table__.update()
        .where(Document.document_id == data['galise'])
        .values(redirects_to=data['carro'])
    )
    session.flush()
    analysed = list(
        runs.analyse(
            session,
            state,
            runs.read_feedback(session),
            runs.load.read_locales(session, ids={data['route']}),
        )
    )
    targets = {row['target_id'] for *_, rows, _, _ in analysed for row in rows}
    assert data['galise'] not in targets


def test_correction_written_during_a_run(session, data):
    """The decisions read again under the lock: the same pairs as the feedback."""
    state = runs.State()
    runs.full_run(session, state, T0)
    analysed = list(
        runs.analyse(
            session,
            state,
            runs.read_feedback(session),
            runs.load.read_locales(session, ids={data['route']}),
        )
    )
    session.add(correction(data, reverted_at=T0))
    session.commit()

    runs.write(session, analysed, T1, runs.Counts())

    # neither the one suggested before (not that one here) nor the one linked
    # instead (its link undone)
    found = suggestions(session, data['route'])
    assert ('add', data['galise']) not in found
    assert ('add', data['carro']) not in found
    assert runs.read_feedback(session).excluded >= {
        (data['route'], 'fr', 'add', data['galise']),
        (data['route'], 'fr', 'add', data['carro']),
    }


def test_decisions_written_during_a_run(session, data):
    """A run does not write back what a moderator set aside since it read them."""
    state = runs.State()
    runs.full_run(session, state, T0)
    feedback = runs.read_feedback(session)
    analysed = list(
        runs.analyse(
            session,
            state,
            feedback,
            runs.load.read_locales(session, ids={data['route']}),
        )
    )
    # meanwhile: a pair dismissed, a name set aside
    session.add(
        LinkSuggestionDecision(
            document_id=data['route'],
            lang='fr',
            action='add',
            target_id=data['galise'],
            key='pointe de la galise',
            rule='assoc_full',
            level='high',
            matched='Pointe de la Galise',
            outcome=DISMISSED,
        )
    )
    session.add(LinkSuggestionKeyOverride(key='refuge du carro', action='block'))
    session.commit()

    runs.write(session, analysed, T1, runs.Counts())

    assert suggestions(session, data['route']) == {}


def test_dismissal_undone_during_a_run(session, data):
    """A run keeps a suggestion whose dismissal was undone since it read them."""
    state = runs.State()
    runs.full_run(session, state, T0)
    pair = ('add', data['galise'])
    assert pair in suggestions(session, data['route'])
    dismissal = LinkSuggestionDecision(
        document_id=data['route'],
        lang='fr',
        action='add',
        target_id=data['galise'],
        key='pointe de la galise',
        rule='assoc_full',
        level='high',
        matched='Pointe de la Galise',
        outcome=DISMISSED,
    )
    session.add(dismissal)
    session.commit()
    analysed = list(
        runs.analyse(
            session,
            state,
            runs.read_feedback(session),
            runs.load.read_locales(session, ids={data['route']}),
        )
    )
    # meanwhile: the dismissal undone
    session.delete(dismissal)
    session.commit()

    runs.write(session, analysed, T1, runs.Counts())

    assert pair in suggestions(session, data['route'])


def test_apply_undone_during_a_run(session, data):
    """A run keeps a suggestion whose apply was undone since it read them."""
    state = runs.State()
    runs.full_run(session, state, T0)
    pair = ('add', data['carro'])
    # applied, then undone: the link removed from the text (as now), the
    # decision deleted after the run read the feedback
    applied = LinkSuggestionDecision(
        document_id=data['route'],
        lang='fr',
        action='add',
        target_id=data['carro'],
        key='refuge du carro',
        rule='assoc_full',
        level='high',
        matched='Refuge du Carro',
        outcome=APPLIED,
    )
    session.add(applied)
    session.commit()
    feedback = runs.read_feedback(session)
    session.delete(applied)
    session.commit()
    analysed = list(
        runs.analyse(
            session,
            state,
            feedback,
            runs.load.read_locales(session, ids={data['route']}),
        )
    )

    runs.write(session, analysed, T1, runs.Counts())

    # not taken for a revert: the moderator withdrew the decision
    assert pair in suggestions(session, data['route'])


def test_text_written_during_a_run(session, data):
    """A run leaves the suggestions of a text written since it read it."""
    state = runs.State()
    runs.full_run(session, state, T0)
    route = session.get(Route, data['route'])
    text = route.locales[0].description
    pair = ('add', data['galise'])
    assert pair in suggestions(session, data['route'])
    # read linked (an apply), then written without the link (its undo, the
    # suggestion put back) before the run writes
    linked = text.replace(
        'Pointe de la Galise', f'[[waypoints/{data["galise"]}|Pointe de la Galise]]'
    )
    assert linked != text
    edit_route(session, data, linked)
    session.commit()
    analysed = list(
        runs.analyse(
            session,
            state,
            runs.read_feedback(session),
            runs.load.read_locales(session, ids={data['route']}),
        )
    )
    edit_route(session, data, text)
    session.commit()

    runs.write(session, analysed, T1, runs.Counts())

    assert pair in suggestions(session, data['route'])
    assert decisions(session, data['route']) == []
    # seen by the run: not forgotten as a locale gone
    assert session.get(LinkSuggestionLocale, (data['route'], 'fr')).analysed_at == T1


def test_pattern_ignores_accents():
    assert re.fullmatch(runs._pattern('percee'), 'percée')
    assert re.fullmatch(runs._pattern('percee'), 'percee')
    assert not re.fullmatch(runs._pattern('percee'), 'parcee')


def test_pattern_matches_the_letters_folded_as_the_matching():
    for title in ('Świnica', 'Łomnica', 'Ötztal', 'Kõrge'):
        folded = runs.fold_word(title)
        assert re.fullmatch(runs._pattern(folded), title, re.IGNORECASE), title


def test_pattern_matches_the_letters_folded_in_two():
    assert re.fullmatch(runs._pattern('coeur'), 'Cœur', re.IGNORECASE)
    assert re.fullmatch(runs._pattern('coeur'), 'coeur', re.IGNORECASE)
    assert re.fullmatch(runs._pattern('strasse'), 'Straße', re.IGNORECASE)
    assert re.fullmatch(runs._pattern('percee'), 'Percée', re.IGNORECASE)


def test_documents_naming_a_ligature(session, data):
    edit_route(session, data, 'Monter au Lac du Cœur.')
    assert runs.documents_naming(session, {'coeur'}) >= {data['route']}


def test_documents_naming_any_latin_letter(session, data):
    edit_route(session, data, 'Monter à la Świnica.')
    assert runs.documents_naming(session, {'swinica'}) >= {data['route']}


def test_documents_naming_a_name_of_short_words(session, data):
    edit_route(session, data, "Passer le Col-du-Lac, puis le col d'Ane.")
    assert runs.documents_naming(session, {'col du lac'}) >= {data['route']}
    assert data['route'] not in runs.documents_naming(session, {'col du lin'})


def test_run_kinds(session, data, monkeypatch):
    state = runs.State()
    assert runs.run(session, state, T0) == FULL
    assert runs.run(session, state, T1) == INCREMENTAL
    # a new process: the index loaded again, the targets compared
    assert runs.run(session, runs.State(), T1 + timedelta(minutes=10)) == INCREMENTAL
    kinds = session.execute(
        select(LinkSuggestionRun.kind, LinkSuggestionRun.error).order_by(
            LinkSuggestionRun.started_at
        )
    ).all()
    assert kinds[-3:] == [(FULL, None), (INCREMENTAL, None), (INCREMENTAL, None)]
    # a week later: still incremental; a month later: the full run again
    assert runs.run(session, state, T0 + timedelta(days=7)) == INCREMENTAL
    assert runs.run(session, state, T0 + timedelta(days=30)) == FULL


def test_full_run_killed_not_started_again_at_once(session, data, monkeypatch):
    """A process killed during the full run (lack of memory) restarts on edits."""
    state = runs.State()
    assert runs.run(session, state, T0) == FULL

    def killed(*_):
        # the record of the start stays, as the kill leaves it
        session.commit()
        raise SystemExit

    monkeypatch.setattr(runs, 'RULES_VERSION', runs.RULES_VERSION + 1)
    monkeypatch.setattr(runs, 'full_run', killed)
    with pytest.raises(SystemExit):
        runs.run(session, state, T1)
    started = session.execute(
        select(LinkSuggestionRun.kind, LinkSuggestionRun.error).order_by(
            LinkSuggestionRun.started_at.desc()
        )
    ).first()
    assert started == (FULL, runs.NOT_FINISHED)
    monkeypatch.undo()
    monkeypatch.setattr(runs, 'RULES_VERSION', runs.RULES_VERSION + 1)
    # a new process: the incremental runs until the retry delay
    later = T1 + timedelta(minutes=10)
    assert runs.run(session, runs.State(), later) == INCREMENTAL
    assert runs.run(session, runs.State(), T1 + runs.FULL_RETRY) == FULL
    assert runs.run(session, runs.State(), T1 + runs.FULL_RETRY * 2) == INCREMENTAL


def test_full_run_failed_recorded_once(session, data, monkeypatch):
    def failed(*_):
        raise RuntimeError('failed')

    monkeypatch.setattr(runs, 'full_run', failed)
    with pytest.raises(RuntimeError):
        runs.run(session, runs.State(), T0)
    rows = session.execute(
        select(LinkSuggestionRun.kind, LinkSuggestionRun.error)
    ).all()
    assert rows == [(FULL, "RuntimeError('failed')")]
    assert runs.run(session, runs.State(), T1) == INCREMENTAL


def _full(started_at, rules_version=None):
    if rules_version is None:
        rules_version = runs.RULES_VERSION
    return SimpleNamespace(started_at=started_at, rules_version=rules_version)


def test_full_run_due():
    done = _full(T0)
    assert runs.full_run_due(None, T0)
    assert not runs.full_run_due(done, T1, done)
    assert runs.full_run_due(done, T0 + runs.FULL_EVERY, done)
    # started again a month later, killed: the retry a day after
    month = _full(T0 + runs.FULL_EVERY)
    assert not runs.full_run_due(done, month.started_at + timedelta(hours=1), month)
    assert runs.full_run_due(done, month.started_at + runs.FULL_RETRY, month)
    assert not runs.full_run_due(None, T1, _full(T0))
    assert runs.full_run_due(None, T0 + runs.FULL_RETRY, _full(T0))


def test_full_run_due_at_once_for_new_rules():
    """A full run of the old rules killed: new rules are not delayed by it."""
    old = runs.RULES_VERSION - 1
    done = _full(T0, old)
    killed = _full(T1, old)
    assert runs.full_run_due(done, T1 + timedelta(minutes=10), killed)
    assert runs.full_run_due(None, T1 + timedelta(minutes=10), killed)
    # killed with the new rules: the retry a day after
    assert not runs.full_run_due(done, T1 + timedelta(minutes=10), _full(T1))


def test_run_in_a_niced_thread(monkeypatch):
    niced = []
    monkeypatch.setattr(
        job.os, 'setpriority', lambda which, who, nice: niced.append((who, nice))
    )
    caller = threading.get_native_id()
    assert job._low_priority(lambda a, b: (a, b, threading.get_native_id()), 1, 2)[
        :2
    ] == (1, 2)
    [(who, nice)] = niced
    assert who != caller
    assert nice == job.NICE

    def failing():
        raise ValueError('run')

    with pytest.raises(ValueError, match='run'):
        job._low_priority(failing)


def test_run_not_niced_still_runs(monkeypatch):
    def refused(*_):
        raise PermissionError

    monkeypatch.setattr(job.os, 'setpriority', refused)
    assert job._low_priority(lambda: 'done') == 'done'


class _Session:
    """What a child of `_full_run_in_child` does with the session: nothing here."""

    def __init__(self, *_, **__):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def _fake_session():
    return SimpleNamespace(
        get_bind=lambda: SimpleNamespace(pool=object(), dispose=lambda close: None)
    )


def test_full_run_in_a_child_process(monkeypatch):
    """The full run in a process of its own, which sends back its names."""

    def full_run(session, state, now):
        state.names = f'names of {os.getpid()}'
        return 'counts', os.getpid()

    monkeypatch.setattr(job, 'Session', _Session)
    monkeypatch.setattr(runs, 'full_run', full_run)
    state = runs.State(names='old names')
    counts, pid = job._full_run_in_child(_fake_session(), state, T0)
    assert counts == 'counts'
    assert pid != os.getpid()
    # those of the signatures the child stored
    assert state.names == f'names of {pid}'
    assert state.since == T0


def test_full_run_in_a_child_process_failed(monkeypatch):
    def failed(*_):
        raise ValueError('failed')

    monkeypatch.setattr(job, 'Session', _Session)
    monkeypatch.setattr(runs, 'full_run', failed)
    state = runs.State(names='old names')
    with pytest.raises(RuntimeError, match=re.escape("ValueError('failed')")):
        job._full_run_in_child(_fake_session(), state, T0)
    assert state.names is None


def test_full_run_in_a_child_process_killed_while_sending(monkeypatch):
    """Killed during the transfer of its names: a failed run, the child waited for."""

    def send(connection, obj):
        # the start of a message of 1 MB (the length, then a few bytes)
        connection._send(struct.pack('!i', 1_000_000) + b'names')
        os.kill(os.getpid(), signal.SIGKILL)

    monkeypatch.setattr(job, 'Session', _Session)
    monkeypatch.setattr(runs, 'full_run', lambda *_: 'counts')
    monkeypatch.setattr(multiprocessing.connection.Connection, 'send', send)
    with pytest.raises(RuntimeError, match='ended with code -9'):
        job._full_run_in_child(_fake_session(), runs.State(), T0)


def test_cpu_time_of_the_children():
    """The CPU of a full run done in a child process is counted (`run`)."""
    before = runs._cpu_time()
    busy = (
        'import time\n'
        'end = time.process_time() + 0.3\n'
        'while time.process_time() < end: pass'
    )
    subprocess.run([sys.executable, '-c', busy], check=True)  # nosec B603
    assert runs._cpu_time() - before >= 0.25


def test_full_run_in_a_child_process_killed(monkeypatch):
    """The child killed (lack of memory): a failed run, the scheduler goes on."""

    def killed(*_):
        os.kill(os.getpid(), signal.SIGKILL)

    monkeypatch.setattr(job, 'Session', _Session)
    monkeypatch.setattr(runs, 'full_run', killed)
    with pytest.raises(RuntimeError, match='ended with code -9'):
        job._full_run_in_child(_fake_session(), runs.State(), T0)


def test_full_run_when_the_rules_change(session, data, monkeypatch):
    state = runs.State()
    assert runs.run(session, state, T0) == FULL
    assert runs.run(session, state, T1) == INCREMENTAL
    versions = session.execute(select(LinkSuggestionRun.rules_version)).scalars()
    assert set(versions) == {runs.RULES_VERSION}
    # a deploy with other rules: every text analysed again, once
    monkeypatch.setattr(runs, 'RULES_VERSION', runs.RULES_VERSION + 1)
    assert runs.run(session, state, T1 + timedelta(minutes=10)) == FULL
    assert runs.run(session, state, T1 + timedelta(minutes=20)) == INCREMENTAL


def carro_decision(data, doc_id, target_id, outcome):
    return LinkSuggestionDecision(
        document_id=doc_id,
        lang='fr',
        action='add',
        target_id=target_id,
        key='refuge du carro',
        rule='assoc_full',
        level='high',
        matched='Refuge du Carro',
        outcome=outcome,
    )


def test_name_lowered_then_put_back_without_edit(session, data, monkeypatch):
    state = runs.State()
    runs.full_run(session, state, T0)
    assert suggestions(session, data['route'])[('add', data['carro'])].level == 'high'
    # nothing edited since: only the feedback changed
    monkeypatch.setattr(runs, 'edited_since', lambda *_: set())

    # dismissed in other texts: the name down to check, in the route too
    for doc_id in (data['far'], data['personal'], data['galise']):
        for target_id in (data['galise'], data['carro']):
            session.add(carro_decision(data, doc_id, target_id, DISMISSED))
    session.flush()
    runs.incremental_run(session, state, T0 + timedelta(minutes=10))
    assert suggestions(session, data['route'])[('add', data['carro'])].level == 'check'
    assert runs.read_key_levels(session) == {'refuge du carro': 'check'}

    # a moderator puts it back
    session.add(LinkSuggestionKeyOverride(key='refuge du carro', action='allow'))
    session.flush()
    runs.incremental_run(session, state, T0 + timedelta(minutes=20))
    assert suggestions(session, data['route'])[('add', data['carro'])].level == 'high'
    assert runs.read_key_levels(session) == {}


def test_name_set_aside_then_put_back_found_again(session, data, monkeypatch):
    state = runs.State()
    runs.full_run(session, state, T0)
    monkeypatch.setattr(runs, 'edited_since', lambda *_: set())
    # set aside by a moderator: the endpoint removes its suggestions at once
    session.add(LinkSuggestionKeyOverride(key='refuge du carro', action='block'))
    session.execute(
        LinkSuggestion.__table__.delete().where(LinkSuggestion.key == 'refuge du carro')
    )
    session.flush()
    runs.incremental_run(session, state, T0 + timedelta(minutes=10))
    assert ('add', data['carro']) not in suggestions(session, data['route'])
    assert runs.read_key_levels(session) == {'refuge du carro': 'block'}

    # put back: no suggestion of it is left, the texts naming it are found
    session.execute(
        LinkSuggestionKeyOverride.__table__.delete().where(
            LinkSuggestionKeyOverride.key == 'refuge du carro'
        )
    )
    session.flush()
    runs.incremental_run(session, state, T0 + timedelta(minutes=20))
    assert ('add', data['carro']) in suggestions(session, data['route'])
    assert runs.read_key_levels(session) == {}


def test_levels_unchanged_analyse_nothing(session, data, monkeypatch):
    state = runs.State()
    runs.full_run(session, state, T0)
    monkeypatch.setattr(runs, 'edited_since', lambda *_: set())
    counts = runs.incremental_run(session, state, T0 + timedelta(minutes=10))
    assert counts.locales == 0


def test_key_words():
    assert runs.key_words(['refuge du carro']) == {'refuge'}
    # no word long enough: the whole name
    assert runs.key_words(['col du lac']) == {'col du lac'}


def block_now(session, key):
    """Set a name aside as the endpoint does: its suggestions removed at once."""
    session.add(LinkSuggestionKeyOverride(key=key, action='block'))
    session.execute(LinkSuggestion.__table__.delete().where(LinkSuggestion.key == key))
    runs.mark_level(session, key, 'block')
    session.flush()


def test_name_set_aside_then_to_check_before_a_run(session, data, monkeypatch):
    state = runs.State()
    runs.full_run(session, state, T0)
    monkeypatch.setattr(runs, 'edited_since', lambda *_: set())
    block_now(session, 'refuge du carro')
    # to check, before any run: no suggestion left to mark
    override = session.get(LinkSuggestionKeyOverride, 'refuge du carro')
    override.action = 'check'
    runs.mark_level(session, 'refuge du carro', 'check')
    session.flush()
    assert runs.read_key_levels(session) == {'refuge du carro': 'block'}
    runs.incremental_run(session, state, T0 + timedelta(minutes=10))
    assert suggestions(session, data['route'])[('add', data['carro'])].level == 'check'
    assert runs.read_key_levels(session) == {'refuge du carro': 'check'}


def test_name_set_aside_then_put_back_before_a_run(session, data, monkeypatch):
    state = runs.State()
    runs.full_run(session, state, T0)
    monkeypatch.setattr(runs, 'edited_since', lambda *_: set())
    block_now(session, 'refuge du carro')
    session.execute(LinkSuggestionKeyOverride.__table__.delete())
    session.flush()
    runs.incremental_run(session, state, T0 + timedelta(minutes=10))
    assert suggestions(session, data['route'])[('add', data['carro'])].level == 'high'
    assert runs.read_key_levels(session) == {}


def test_run_stopped_is_done_again(session, data, monkeypatch):
    state = runs.State()
    runs.full_run(session, state, T0)
    monkeypatch.setattr(runs, 'edited_since', lambda *_: set())
    session.add(LinkSuggestionKeyOverride(key='refuge du carro', action='block'))
    session.flush()

    def stopped(session, *_):
        # a batch written (its suggestions removed), then the run stops
        session.execute(
            LinkSuggestion.__table__.delete().where(
                LinkSuggestion.key == 'refuge du carro'
            )
        )
        raise RuntimeError('stopped')

    monkeypatch.setattr(runs, 'write', stopped)
    with pytest.raises(RuntimeError):
        runs.incremental_run(session, state, T0 + timedelta(minutes=10))
    assert runs.read_key_levels(session) == {'refuge du carro': 'pending'}

    # put back before the next run: the texts naming it are analysed again
    monkeypatch.undo()
    monkeypatch.setattr(runs, 'edited_since', lambda *_: set())
    session.execute(LinkSuggestionKeyOverride.__table__.delete())
    session.flush()
    runs.incremental_run(session, state, T0 + timedelta(minutes=10))
    assert ('add', data['carro']) in suggestions(session, data['route'])
    assert runs.read_key_levels(session) == {}


def test_job_setting():
    assert not job.link_suggestions_enabled({})
    assert job.link_suggestions_enabled({'link_suggestions.enabled': 'true'})
