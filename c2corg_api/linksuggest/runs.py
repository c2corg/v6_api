"""The runs of the job: keep the suggestions of the collaborative texts up to date.

- The full run (at the first start, when the rules changed (`RULES_VERSION`),
  and monthly, a safety net): the capitalization rates of all the texts, then
  every locale analysed (15 minutes on production).
- The incremental run (every 10 minutes): the documents edited or associated
  since the last run, the texts naming a target renamed or moved, and the
  texts of a name whose level the feedback changed (set aside, to check, put
  back). The names stay in memory between the runs (`State`, about 20 MB); at
  a start, they are loaded (10 s) and the targets compared with the
  signatures stored at the last run. The rest (the targets, places and
  associations) is read for each batch of texts (`load.batch_index`).

A full run killed (lack of memory) or failed is not started again before
`FULL_RETRY`: the incremental runs go on meanwhile.

The functions take a SQLAlchemy session; each batch of locales is committed.

Each locale analysed has its suggestions replaced; what became of the old ones
is recorded as decisions:

- a document to link, linked nowhere before, now linked by a contributor:
  `linked_by_contributor`;
- a link applied by a moderator, then removed (the job suggests it again, and
  its document is linked nowhere any more): the decision gets `reverted_at`,
  and the pair is not suggested again.

The feedback, read at each run: a pair dismissed or reverted is never
suggested again; a name often dismissed goes down to `check`, then is set
aside; a moderator's override wins. See docs/link-suggestions.md.
"""

import itertools
import logging
import os
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import (
    bindparam,
    delete,
    distinct,
    func,
    insert,
    select,
    text,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert

from c2corg_api.linksuggest import load
from c2corg_api.linksuggest.analyse import (
    ADD,
    BLOCK,
    CHECK,
    RULES_VERSION,
    analyse_locale,
)
from c2corg_api.linksuggest.index import Index
from c2corg_api.linksuggest.matching import cap_rate, count_capitalized, new_counts
from c2corg_api.linksuggest.names import (
    SOURCE_TYPES,
    TEXT_FIELDS,
    WORD_RE,
    fold_word,
    key_variants,
    linked_targets,
    name_key,
)
from c2corg_api.models.document import DocumentLocale
from c2corg_api.models.link_suggestion import (
    APPLIED,
    CORRECTED,
    DISMISSED,
    FULL,
    INCREMENTAL,
    LINKED_BY_CONTRIBUTOR,
    LinkSuggestion,
    LinkSuggestionCapRate,
    LinkSuggestionDecision,
    LinkSuggestionKeyLevel,
    LinkSuggestionKeyOverride,
    LinkSuggestionLocale,
    LinkSuggestionRun,
    LinkSuggestionTarget,
)

log = logging.getLogger(__name__)

# the full run again, whatever changed: a safety net (an edit missed, the
# capitalization rates, which the incremental runs do not update)
FULL_EVERY = timedelta(days=30)
# a full run started and not finished (killed, failed): not again before
FULL_RETRY = timedelta(days=1)
# the error of a full run until it ends
NOT_FINISHED = 'not finished (stopped, or still running)'
# the feedback per name (decisions on links to add)
CHECK_MIN_DECISIONS, CHECK_DISMISSED = 5, 0.5
BLOCK_MIN_DECISIONS, BLOCK_DISMISSED = 10, 0.8
# a moderator's override of a name
ALLOW = 'allow'
OVERRIDES = (BLOCK, CHECK, ALLOW)

# the locales written at once
WRITE_BATCH = 500
# the locales analysed with one index (read for them from the database)
ANALYSE_BATCH = 500
# an edit committed while a run reads is seen by the next one
SINCE_MARGIN = timedelta(minutes=2)
# a word of a title looked for in the texts: the longest, at least so long
SEARCH_MIN_CHARS = 4
# the stored level of a name while a run analyses its texts again (not a level
# of the feedback: a run stopped before the end is done again)
PENDING = 'pending'

_TABLES = {
    'suggestions': LinkSuggestion.__table__,
    'decisions': LinkSuggestionDecision.__table__,
    'locales': LinkSuggestionLocale.__table__,
    'targets': LinkSuggestionTarget.__table__,
    'cap_rates': LinkSuggestionCapRate.__table__,
    'overrides': LinkSuggestionKeyOverride.__table__,
    'key_levels': LinkSuggestionKeyLevel.__table__,
    'runs': LinkSuggestionRun.__table__,
}


@dataclass
class State:
    """What a job process keeps between its runs."""

    names: object = None  # index.Names
    # the start of the last run done (the next looks at the edits since)
    since: datetime | None = None
    # documents to analyse at the next run (around the targets changed while
    # no process ran)
    pending: set = field(default_factory=set)
    # their signatures, stored once those documents are analysed
    pending_signatures: dict = field(default_factory=dict)


# a key of pg_advisory_xact_lock: the moderators' decisions and the writes of the
# job, one at a time (a run does not write back what a moderator just set aside)
DECISIONS_LOCK_KEY = 0x6C6E6B64  # "lnkd"


def lock_decisions(session):
    """Wait for the decisions being written; hold the lock until the commit."""
    session.execute(
        text('select pg_advisory_xact_lock(:key)'), {'key': DECISIONS_LOCK_KEY}
    )


@contextmanager
def _transaction(session):
    """Commit the writes of the block (and the reads before), or roll back."""
    try:
        yield
    except BaseException:
        session.rollback()
        raise
    session.commit()


@dataclass
class Feedback:
    """What the decisions say, read at each run."""

    key_levels: dict = field(default_factory=dict)  # {key: BLOCK or CHECK}
    # (document_id, lang, action, target_id) never suggested again
    excluded: set = field(default_factory=set)
    # the same pairs, applied by a moderator, still linked: {pair: decision ids}
    # (one per mention linked)
    applied: dict = field(default_factory=dict)
    # the pairs a moderator corrected (linked to another document instead):
    # {pair suggested: pairs linked}, a mention each
    corrections: dict = field(default_factory=dict)


def excluded_pairs(doc_id, lang, action, target, corrected, outcome, reverted_at):
    """Return the pairs a decision keeps from being suggested again.

    Dismissed: its pair. Corrected to another document: the one suggested (not
    that one here), and the one linked once reverted. Reverted: its pair.
    """
    if outcome == DISMISSED:
        return {(doc_id, lang, action, target)}
    if outcome == CORRECTED and corrected is not None:
        pairs = {(doc_id, lang, action, target)}
        if reverted_at is not None:
            pairs.add((doc_id, lang, action, corrected))
        return pairs
    if reverted_at is not None:
        return {(doc_id, lang, action, target)}
    return set()


@dataclass
class Counts:
    locales: int = 0
    added: int = 0
    removed: int = 0


def decided_texts(d):
    """Return the counts of the decisions and dismissals of a name, for a select.

    Each text and document once: several mentions linked there are one opinion
    on the name, as a dismissal, which is about all of them.
    """
    texts = func.count(distinct(tuple_(d.document_id, d.lang, d.target_id)))
    return texts, texts.filter(d.outcome == DISMISSED)


def name_levels(session, keys=None):
    """Return {key: BLOCK or CHECK}: the names the decisions or the moderators lowered.

    Of all the names (the job), or of some (`keys`).
    """
    decisions = _TABLES['decisions'].c
    levels = {}
    if keys is not None and not keys:
        return levels
    total, dismissed = decided_texts(decisions)
    query = (
        select(decisions.key, total, dismissed)
        .where(decisions.action == ADD)
        .group_by(decisions.key)
    )
    overrides = _TABLES['overrides'].c
    override_query = select(overrides.key, overrides.action)
    if keys is not None:
        cut = {k[:250] for k in keys}
        query = query.where(decisions.key.in_(cut))
        override_query = override_query.where(overrides.key.in_(cut))
    for key, total, n_dismissed in session.execute(query):
        share = n_dismissed / total
        if total >= BLOCK_MIN_DECISIONS and share >= BLOCK_DISMISSED:
            levels[key] = BLOCK
        elif total >= CHECK_MIN_DECISIONS and share > CHECK_DISMISSED:
            levels[key] = CHECK
    for key, action in session.execute(override_query):
        if action == ALLOW:
            levels.pop(key, None)
        else:
            levels[key] = action
    return levels


def read_feedback(session, document_id=None, lang=None, with_levels=True):
    """Read the feedback of the decisions and the moderators' overrides.

    All of it (the job), or the decisions of one locale (`document_id`,
    `lang`: the match route, which reads the levels of its names apart).
    """
    decisions = _TABLES['decisions'].c
    feedback = Feedback(key_levels=name_levels(session) if with_levels else {})
    query = select(
        decisions.id,
        decisions.document_id,
        decisions.lang,
        decisions.action,
        decisions.target_id,
        decisions.corrected_target_id,
        decisions.outcome,
        decisions.reverted_at,
    )
    if document_id is not None:
        query = query.where(
            decisions.document_id == document_id, decisions.lang == lang
        )
    rows = session.execute(query)
    for id_, doc_id, lang, action, target, corrected, outcome, reverted_at in rows:
        decision = (doc_id, lang, action, target, corrected, outcome, reverted_at)
        feedback.excluded |= excluded_pairs(*decision)
        if outcome not in (APPLIED, CORRECTED) or reverted_at is not None:
            continue
        pair = (doc_id, lang, action, target)
        if outcome == CORRECTED and corrected is not None:
            # linked to another document: reverted when that link goes
            instead = (doc_id, lang, action, corrected)
            feedback.corrections.setdefault(pair, set()).add(instead)
            pair = instead
        feedback.applied.setdefault(pair, []).append(id_)
    return feedback


def _row(doc_id, lang, version, s):
    return {
        'document_id': doc_id,
        'lang': lang,
        'locale_version': version,
        'action': s.action,
        'field': s.field,
        'start_pos': s.start,
        'end_pos': s.end,
        'matched': s.matched[:250],
        'key': s.key[:250],
        'target_id': s.target_id,
        'current_target_id': s.current_target_id,
        'rule': s.rule,
        'level': s.level,
        'associated': s.associated,
        'distance_km': s.distance_km,
        'capitalized': s.capitalized,
        'linked': s.linked,
        'main': s.main,
    }


def analyse(session, state, feedback, locales):
    """Analyse locales: yield (doc_id, lang, version, rows, linked ids, reverted).

    By batches, each with the index of its documents (`load.batch_index`).
    reverted: the decisions of the pairs applied, then unlinked (suggested again).
    """
    for batch in itertools.batched(locales, ANALYSE_BATCH, strict=False):
        index = load.batch_index(session, state.names, batch)
        # the rates of the names written in the batch only
        keys = {span[2] for found in index.spans.values() for span in found}
        rates = read_cap_rates(session, keys)
        for locale in batch:
            yield _analysed(index, rates, feedback, *locale)


def _analysed(index, rates, feedback, doc_id, doc_type, lang, version, fields):
    # the fields in the order of the page
    ordered = {f: fields[f] for f in _FIELD_ORDER if f in fields}
    suggestions = analyse_locale(
        index,
        rates,
        doc_id,
        lang,
        ordered,
        key_levels=feedback.key_levels,
        doc_type=doc_type,
    )
    linked = set()
    for t in ordered.values():
        linked |= linked_targets(t)
    rows, reverted = [], []
    seen = set()
    for s in suggestions:
        pair = (doc_id, lang, s.action, s.target_id)
        for instead in feedback.corrections.get(pair, ()):
            if instead in feedback.applied and instead[3] not in linked:
                # suggested again as before its correction, the document linked
                # instead no more: the correction reverted (its words may not
                # name that document)
                reverted += feedback.applied.pop(instead)
                feedback.excluded.add(instead)
        place = (s.action, s.field, s.start)
        if place in seen:
            continue
        seen.add(place)
        if pair in feedback.applied and s.target_id not in linked:
            # applied, and no more linked (another mention is suggested as the
            # others while it is): reverted, not suggested again. Kept
            # for the decisions read again under the lock: marked reverted
            # there, it is dropped; undone since (the decision deleted, its
            # link removed by the undo), it is suggested again (_decided_since).
            # Reverted too when another mention was dismissed since
            reverted += feedback.applied.pop(pair)
            feedback.excluded.add(pair)
        # the pairs excluded are kept too: one undone since the feedback was
        # read is suggested again (_decided_since)
        rows.append(_row(doc_id, lang, version, s))
    return doc_id, lang, version, rows, linked, reverted


_FIELD_ORDER = [f for fields in TEXT_FIELDS.values() for f in fields]


def write(session, analysed, now, counts):
    """Replace the suggestions of the locales analysed, in batches.

    The documents to link that a contributor linked since are recorded as such.
    """
    batch = []
    for item in analysed:
        batch.append(item)
        if len(batch) >= WRITE_BATCH:
            _write_batch(session, batch, now, counts)
            batch = []
    if batch:
        _write_batch(session, batch, now, counts)


def _current(session, batch):
    """Keep the locales of a batch still at the version analysed (under the lock).

    One written since (an edit, an apply or its undo) keeps its suggestions:
    replaced from the text before, they would lose one put back by an undo, or
    record a link removed since as written by a contributor. The run after
    analyses it again (an edited document).
    """
    dl = DocumentLocale.__table__.c
    keys = [(doc_id, lang) for doc_id, lang, *_ in batch]
    versions = dict(
        ((doc_id, lang), version)
        for doc_id, lang, version in session.execute(
            select(dl.document_id, dl.lang, dl.version).where(
                tuple_(dl.document_id, dl.lang).in_(keys)
            )
        )
    )
    return [item for item in batch if versions.get(item[:2]) == item[2]]


def _write_batch(session, batch, now, counts):
    suggestions = _TABLES['suggestions']
    s = suggestions.c
    analysed = batch
    with _transaction(session):
        lock_decisions(session)
        batch = _current(session, batch)
        keys = [(doc_id, lang) for doc_id, lang, *_ in batch]
        linked = {(doc_id, lang): ids for doc_id, lang, _, _, ids, _ in batch}
        old = session.execute(
            select(
                s.document_id,
                s.lang,
                s.action,
                s.target_id,
                s.current_target_id,
                s.key,
                s.rule,
                s.level,
                s.matched,
                s.linked,
                s.main,
            ).where(tuple_(s.document_id, s.lang).in_(keys))
        ).all()
        outcomes = [
            {
                'document_id': doc_id,
                'lang': lang,
                'action': action,
                'target_id': target_id,
                'current_target_id': current,
                'key': key,
                'rule': rule,
                'level': level,
                'matched': matched,
                'outcome': LINKED_BY_CONTRIBUTOR,
                'decided_at': now,
            }
            for (
                doc_id,
                lang,
                action,
                target_id,
                current,
                key,
                rule,
                level,
                matched,
                was_linked,
                main,
            ) in old
            # its first link: once per document, whatever its mentions
            if action == ADD
            and main
            and not was_linked
            and target_id in linked[(doc_id, lang)]
        ]
        if outcomes:
            session.execute(insert(_TABLES['decisions']), outcomes)
        reverted = [d for *_, ids in batch for d in ids]
        if reverted:
            d = _TABLES['decisions'].c
            session.execute(
                update(_TABLES['decisions'])
                .where(d.id.in_(reverted))
                .values(reverted_at=now)
            )
        session.execute(
            delete(suggestions).where(tuple_(s.document_id, s.lang).in_(keys))
        )
        rows = [r for _, _, _, rs, _, _ in batch for r in rs]
        rows = _existing_targets(session, rows)
        rows = _decided_since(session, keys, rows)
        if rows:
            session.execute(insert(suggestions), rows)
        locales = _TABLES['locales']
        statement = pg_insert(locales).values(
            [
                {'document_id': d, 'lang': lang, 'version': v, 'analysed_at': now}
                for d, lang, v, *_ in analysed
            ]
        )
        session.execute(
            statement.on_conflict_do_update(
                index_elements=['document_id', 'lang'],
                set_={
                    'version': statement.excluded.version,
                    'analysed_at': statement.excluded.analysed_at,
                },
            )
        )
    counts.locales += len(batch)
    counts.added += len(rows)
    counts.removed += len(old)


def _decided_since(session, keys, rows):
    """Follow the decisions as they are now (under the lock), not as read before.

    A pair dismissed, or a name set aside, is dropped; a name to check is lowered.
    """
    if not rows:
        return rows
    d = _TABLES['decisions'].c
    excluded = set()
    for decision in session.execute(
        select(
            d.document_id,
            d.lang,
            d.action,
            d.target_id,
            d.corrected_target_id,
            d.outcome,
            d.reverted_at,
        ).where(
            tuple_(d.document_id, d.lang).in_(keys),
            (d.outcome.in_([DISMISSED, CORRECTED])) | d.reverted_at.is_not(None),
        )
    ):
        excluded |= excluded_pairs(*decision)
    o = _TABLES['overrides'].c
    overrides = dict(
        session.execute(
            select(o.key, o.action).where(o.action.in_([BLOCK, CHECK]))
        ).all()
    )
    result = []
    for r in rows:
        if (r['document_id'], r['lang'], r['action'], r['target_id']) in excluded:
            continue
        override = overrides.get(r['key']) if r['action'] == ADD else None
        if override == BLOCK:
            continue
        if override == CHECK:
            r = {**r, 'level': CHECK}
        result.append(r)
    return result


def _existing_targets(session, rows):
    """Drop the rows about documents that do not exist (a dead link in a text)."""
    ids = {r['target_id'] for r in rows} | {
        r['current_target_id'] for r in rows if r['current_target_id']
    }
    if not ids:
        return rows
    existing = set(
        session.execute(
            text(
                'select document_id from guidebook.documents where document_id in :ids'
            ).bindparams(bindparam('ids', expanding=True)),
            {'ids': list(ids)},
        ).scalars()
    )
    return [
        r
        for r in rows
        if r['target_id'] in existing
        and (r['current_target_id'] is None or r['current_target_id'] in existing)
    ]


def write_cap_rates(session, counts):
    """Replace the capitalization rates; return their number."""
    table = _TABLES['cap_rates']
    rows = [
        {'key': key[:250], 'capitalized': c, 'total': n}
        for key, (c, n) in counts.items()
        if n
    ]
    with _transaction(session):
        session.execute(delete(table))
        for i in range(0, len(rows), 10000):
            session.execute(insert(table), rows[i : i + 10000])
    return len(rows)


def read_cap_rates(session, keys=None):
    """Return the capitalization rates {key: rate}, of some keys or all."""
    c = _TABLES['cap_rates'].c
    query = select(c.key, c.capitalized, c.total)
    if keys is not None:
        if not keys:
            return {}
        query = query.where(c.key.in_({k[:250] for k in keys}))
    rates = {
        key: cap_rate(capitalized, total)
        for key, capitalized, total in session.execute(query)
    }
    if keys is None:
        return rates
    # a key longer than the column: stored cut
    return {k: rates[k[:250]] for k in keys if k[:250] in rates}


def write_signatures(session, current, ids=None):
    """Store the signatures (all of them, or replace those of `ids`)."""
    table = _TABLES['targets']
    with _transaction(session):
        if ids is None:
            session.execute(delete(table))
        else:
            session.execute(delete(table).where(table.c.document_id.in_(list(ids))))
        rows = [{'document_id': i, 'signature': s} for i, s in current.items()]
        for i in range(0, len(rows), 10000):
            session.execute(insert(table), rows[i : i + 10000])


def read_signatures(session, ids=None):
    c = _TABLES['targets'].c
    query = select(c.document_id, c.signature)
    if ids is not None:
        query = query.where(c.document_id.in_(list(ids)))
    return dict(session.execute(query).all())


def read_key_levels(session):
    c = _TABLES['key_levels'].c
    return dict(session.execute(select(c.key, c.level)).all())


def write_key_levels(session, levels, keys=None):
    """Store the levels of the names (all of them, or replace those of `keys`)."""
    table = _TABLES['key_levels']
    with _transaction(session):
        if keys is None:
            session.execute(delete(table))
            rows = levels
        else:
            session.execute(delete(table).where(table.c.key.in_(list(keys))))
            rows = {k: levels[k] for k in keys if k in levels}
        if rows:
            session.execute(
                insert(table), [{'key': k, 'level': v} for k, v in rows.items()]
            )


def mark_level(session, key, level):
    """Store the level the moderation applied to the suggestions of a name.

    Set aside (its suggestions removed), or to check unless set aside: the
    next run then puts them back if the name is allowed again meanwhile.
    """
    table = _TABLES['key_levels']
    stored = session.execute(
        select(table.c.level).where(table.c.key == key)
    ).scalar_one_or_none()
    if level == CHECK and stored in (BLOCK, PENDING):
        return
    session.execute(delete(table).where(table.c.key == key))
    session.execute(insert(table).values(key=key, level=level))


def changed_levels(feedback, stored):
    """Return the names whose level changed since the last run: {key: before}."""
    return {
        key: stored.get(key)
        for key in feedback.key_levels.keys() | stored.keys()
        if feedback.key_levels.get(key) != stored.get(key)
    }


def key_words(keys):
    """Return the longest word of each key and of its spellings, to look for.

    The whole spelling for one without a word long enough (col du lac).
    """
    words = set()
    for key in keys:
        for spelling in [key, *key_variants(key)]:
            long = [w for w in spelling.split() if len(w) >= SEARCH_MIN_CHARS]
            words.add(max(long, key=len) if long else spelling)
    return words


def documents_of_levels(session, changed):
    """Return the documents to analyse again for the names whose level changed.

    changed: {key: level before}. The documents with a suggestion of the name
    (lowered or set aside, or raised); for a name set aside before, of which no
    suggestion is left, or one a run stopped in, the documents naming it.
    """
    if not changed:
        return set()
    s = _TABLES['suggestions'].c
    documents = {
        r[0]
        for r in session.execute(
            select(s.document_id).where(s.key.in_(list(changed))).distinct()
        )
    }
    put_back = [key for key, before in changed.items() if before in (BLOCK, PENDING)]
    return documents | documents_naming(session, key_words(put_back))


def full_run(session, state, now=None):
    """Analyse everything again; return the counts."""
    now = now or datetime.now(UTC)
    state.names, current = load.load_names(session)
    log.info('Link suggestions: %d names of %d targets', len(state.names), len(current))
    counts = new_counts()
    names = Index(state.names)
    for fields in load.read_all_texts(session):
        for t in fields.values():
            count_capitalized(names, t, counts)
    log.info(
        'Link suggestions: %d capitalization rates', write_cap_rates(session, counts)
    )
    feedback = read_feedback(session)
    result = Counts()
    locales = load.read_locales(session)
    write(session, analyse(session, state, feedback, locales), now, result)
    _forget_not_analysed(session, now)
    write_signatures(session, current)
    write_key_levels(session, feedback.key_levels)
    state.since = now
    # the counts and batches gone: the process keeps the names only
    del counts, feedback, current
    load.release_memory()
    return result


def _forget_not_analysed(session, since):
    """Remove the locales and suggestions a full run did not see (deleted...)."""
    locales = _TABLES['locales']
    s = _TABLES['suggestions'].c
    with _transaction(session):
        gone = select(locales.c.document_id, locales.c.lang).where(
            locales.c.analysed_at < since
        )
        session.execute(
            delete(_TABLES['suggestions']).where(
                tuple_(s.document_id, s.lang).in_(gone)
            )
        )
        session.execute(delete(locales).where(locales.c.analysed_at < since))


def edited_since(session, since):
    """Return the documents edited (versions) or (un)associated since a date."""
    rows = session.execute(
        text(
            """
            select v.document_id
            from guidebook.documents_versions v
            join guidebook.history_metadata h on h.id = v.history_metadata_id
            where h.written_at >= :since
            union
            select parent_document_id from guidebook.association_log
            where written_at >= :since
            union
            select child_document_id from guidebook.association_log
            where written_at >= :since
            """
        ),
        {'since': since},
    )
    return {r[0] for r in rows}


def _folded_letters():
    """Return the letters of the Latin alphabets by what they fold to.

    ({'s': 'śşšș...'}, {'oe': 'œ', ...}), as `fold_word` folds them, for the
    regexes looking for a folded word in the texts.
    """
    single, multi = {}, {}
    for first, last in ((0xC0, 0x24F), (0x1E00, 0x1EFF)):
        for code in range(first, last + 1):
            char = chr(code)
            folded = fold_word(char)
            if not char.isalpha() or folded == char.lower() or not folded.isascii():
                continue
            letters = single if len(folded) == 1 else multi
            if char.lower() not in letters.get(folded, ''):
                letters[folded] = letters.get(folded, '') + char.lower()
    return single, multi


_SINGLE_LETTERS, _MULTI_LETTERS = _folded_letters()


def _pattern(word):
    """Return a case-insensitive regex of a folded word, whatever its accents.

    A space stands for any characters between two words (spaces, hyphens,
    apostrophes).
    """
    parts = []
    i = 0
    while i < len(word):
        pair = word[i : i + 2]
        if pair in _MULTI_LETTERS:
            letters = ''.join(_letter(c) for c in pair)
            parts.append(f'(?:{letters}|[{_MULTI_LETTERS[pair]}])')
            i += 2
        elif word[i] == ' ':
            parts.append('[^[:alnum:]]+')
            i += 1
        else:
            parts.append(_letter(word[i]))
            i += 1
    return ''.join(parts)


def _letter(char):
    """Return a regex of a folded letter and of the letters folded to it."""
    others = _SINGLE_LETTERS.get(char)
    return f'[{char}{others}]' if others else re.escape(char)


def search_words(*targets):
    """Return the longest word of each title of targets (folded), to look for."""
    words = set()
    for target in targets:
        if target is None:
            continue
        for title in target.titles.values():
            folded = [fold_word(w) for w in WORD_RE.findall(title)]
            # the other spellings the index matches (a compound in two words)
            key = name_key(title)
            # the name the index matches (without a qualifier in brackets), and
            # its other spellings (a compound in two words)
            spellings = [folded, key.split()] + [k.split() for k in key_variants(key)]
            for spelling in spellings:
                long = [w for w in spelling if len(w) >= SEARCH_MIN_CHARS]
                if long:
                    words.add(max(long, key=len))
    return words


def documents_naming(session, words):
    """Return the documents analysed whose texts contain one of the words."""
    if not words:
        return set()
    pattern = '(' + '|'.join(_pattern(w) for w in sorted(words)) + ')'
    columns = [
        f'{"l" if table == "documents_locales" else table}.{f}'
        for table, fields in TEXT_FIELDS.items()
        for f in fields
    ]
    joins = ' '.join(
        f'left join guidebook.{t} on {t}.id = l.id'
        for t in TEXT_FIELDS
        if t != 'documents_locales'
    )
    condition = ' or '.join(f'{c} ~* :pattern' for c in columns)
    statement = text(
        f"""
        select distinct l.document_id
        from guidebook.documents_locales l
        join guidebook.documents d on d.document_id = l.document_id
        {joins}
        where d.type in :types and d.redirects_to is null and ({condition})
        """  # nosec B608: the tables and fields are constants
    ).bindparams(bindparam('types', expanding=True))
    return {
        r[0]
        for r in session.execute(statement, {'pattern': pattern, 'types': SOURCE_TYPES})
    }


def documents_suggesting(session, target_ids):
    """Return the documents with a suggestion about these targets."""
    if not target_ids:
        return set()
    s = _TABLES['suggestions'].c
    ids = list(target_ids)
    rows = session.execute(
        select(s.document_id)
        .where(s.target_id.in_(ids) | s.current_target_id.in_(ids))
        .distinct()
    )
    return {r[0] for r in rows}


def changed_targets(session, state, edited):
    """Update the names of the edited targets; return the documents around them.

    A target changed (renamed, moved, created, deleted) when its signature
    differs from the one stored. Return (documents, {id: signature or None}).
    """
    if not edited:
        return set(), {}
    stored = read_signatures(session, edited)
    targets, current = {}, {}
    for doc_id, target, point in load.iter_targets(session, edited):
        targets[doc_id] = target
        current[doc_id] = load.signature(target, point)
    changed = {i for i in edited if current.get(i) != stored.get(i)}
    if not changed:
        return set(), {}
    old_keys = state.names.remove(changed)
    for i in changed & targets.keys():
        state.names.add(i, targets[i])
    return around_targets(session, changed, old_keys, targets), {
        i: current.get(i) for i in changed
    }


def around_targets(session, changed, old_keys, targets):
    """Return the documents to analyse around targets changed.

    The texts where their names were or are written (old_keys: the keys they
    had; targets: {id: Target} now), those with a suggestion about them, and
    the documents associated with them.
    """
    words = key_words(old_keys) | search_words(*(targets.get(i) for i in changed))
    documents = documents_naming(session, words) | documents_suggesting(
        session, changed
    )
    # the documents associated with them (the associated mode)
    for a, b in load.read_associations(session, changed):
        documents |= {d for d, other in ((a, b), (b, a)) if other in changed}
    return documents


def incremental_run(session, state, now=None):
    """Analyse the documents edited since the last run, and around targets changed."""
    now = now or datetime.now(UTC)
    since = state.since - SINCE_MARGIN
    edited = edited_since(session, since)
    # the documents edited read again (their places and associations), the
    # signatures of the targets among them compared with those before
    around, changed = changed_targets(session, state, edited)
    # the targets changed while no process ran (seen at the start)
    changed = {**state.pending_signatures, **changed}
    # the names whose level the feedback changed since the last run
    feedback = read_feedback(session)
    levels = changed_levels(feedback, read_key_levels(session))
    documents = edited | around | state.pending | documents_of_levels(session, levels)
    # an association changes the analysis of both ends
    for pair in load.read_associations(session, edited):
        documents.update(pair)
    documents = {
        d
        for d, (doc_type, _) in load.read_documents(session, documents).items()
        if doc_type in SOURCE_TYPES
    }
    result = Counts()
    if levels:
        # until the run is done: a run stopped in its batches is done again
        write_key_levels(session, dict.fromkeys(levels, PENDING), keys=levels)
    if documents:
        locales = load.read_locales(session, ids=documents)
        write(session, analyse(session, state, feedback, locales), now, result)
        _forget_locales_of(session, documents, now)
    if changed:
        write_signatures(
            session, {i: s for i, s in changed.items() if s is not None}, ids=changed
        )
    if levels:
        write_key_levels(session, feedback.key_levels, keys=levels)
    state.since = now
    state.pending = set()
    state.pending_signatures = {}
    return result


def _forget_locales_of(session, documents, now):
    """Remove the suggestions of the locales of these documents not analysed now.

    A locale deleted, a document merged or made personal.
    """
    locales = _TABLES['locales']
    s = _TABLES['suggestions'].c
    ids = list(documents)
    with _transaction(session):
        stale = select(locales.c.document_id, locales.c.lang).where(
            locales.c.document_id.in_(ids), locales.c.analysed_at < now
        )
        session.execute(
            delete(_TABLES['suggestions']).where(
                tuple_(s.document_id, s.lang).in_(stale)
            )
        )
        session.execute(
            delete(locales).where(
                locales.c.document_id.in_(ids), locales.c.analysed_at < now
            )
        )


def start(session, state):
    """Load the names at the start of a process, and see the targets changed since.

    Return the documents to analyse around them (and their signatures).
    """
    state.names, current = load.load_names(session)
    stored = read_signatures(session)
    ids = current.keys() | stored.keys()
    changed = {i for i in ids if current.get(i) != stored.get(i)}
    if not changed:
        return set(), {}
    targets = load.read_targets(session, changed)
    documents = around_targets(session, changed, set(), targets)
    return documents, {i: current.get(i) for i in changed}


def last_runs(session):
    """Return the last runs: full and done, done, and full (done or not).

    The full ones as (start, rules version), the other as its start.
    """
    r = _TABLES['runs'].c
    done = r.error.is_(None)
    last_full = session.execute(
        select(r.started_at, r.rules_version)
        .where(done, r.kind == FULL)
        .order_by(r.started_at.desc())
        .limit(1)
    ).first()
    last = session.execute(select(func.max(r.started_at)).where(done)).scalar()
    last_attempt = session.execute(
        select(r.started_at, r.rules_version)
        .where(r.kind == FULL)
        .order_by(r.started_at.desc())
        .limit(1)
    ).first()
    return last_full, last, last_attempt


def full_run_due(last_full, now, last_attempt=None):
    """Tell whether a full run is due.

    At the first start, when the rules changed since the last one, or a month
    after it; but not again within `FULL_RETRY` of a full run of the same
    rules started and not finished (killed for lack of memory, or failed): a
    process killed during it would otherwise start it again at each restart.
    Rules changed since that run are a full run due at once.
    """
    due = (
        last_full is None
        or last_full.rules_version != RULES_VERSION
        or now - last_full.started_at >= FULL_EVERY
    )
    failed = (
        last_attempt is not None
        and last_attempt.rules_version == RULES_VERSION
        and (last_full is None or last_attempt.started_at > last_full.started_at)
    )
    return due and not (failed and now - last_attempt.started_at < FULL_RETRY)


def record_run(
    session, kind, started_at, duration, cpu, counts=None, error=None, run_id=None
):
    """Record a run, or update the one recorded at its start (run_id)."""
    counts = counts or Counts()
    runs = _TABLES['runs']
    values = dict(
        kind=kind,
        started_at=started_at,
        duration=duration,
        cpu=cpu,
        locales=counts.locales,
        added=counts.added,
        removed=counts.removed,
        error=error,
        rules_version=RULES_VERSION,
    )
    with _transaction(session):
        if run_id is None:
            session.execute(insert(runs).values(**values))
        else:
            session.execute(update(runs).where(runs.c.id == run_id).values(**values))


def record_start(session, kind, started_at):
    """Record a run at its start, as not finished; return its id.

    Committed at once: a process killed during the run leaves it so, which
    `full_run_due` reads.
    """
    run_id = session.execute(
        insert(_TABLES['runs'])
        .values(
            kind=kind,
            started_at=started_at,
            error=NOT_FINISHED,
            rules_version=RULES_VERSION,
        )
        .returning(_TABLES['runs'].c.id)
    ).scalar()
    session.commit()
    return run_id


def _cpu_time():
    """Return the CPU time of the process and of its children waited for.

    The job does the full run in a child process (`full`).
    """
    times = os.times()
    return times.user + times.system + times.children_user + times.children_system


def run(session, state, now=None, full=None):
    """Run what is due: the full run, or the incremental; return its kind.

    full: the function doing the full run, `full_run` by default (the job does
    it in a child process).
    """
    now = now or datetime.now(UTC)
    last_full, last, last_attempt = last_runs(session)
    kind = FULL if full_run_due(last_full, now, last_attempt) else INCREMENTAL
    run_id = record_start(session, kind, now) if kind == FULL else None
    started, cpu = time.monotonic(), _cpu_time()
    try:
        if kind == FULL:
            counts = (full or full_run)(session, state, now)
        else:
            if state.names is None:
                # no run done yet (the first full run killed): the edits since
                # its start, the rest analysed when it is retried
                state.since = last or (last_attempt and last_attempt.started_at)
                documents, changed = start(session, state)
                # analysed with the edits since the last run (below), their
                # signatures stored after them
                state.pending = documents
                state.pending_signatures = changed
            counts = incremental_run(session, state, now)
    except Exception as e:
        # the names may be half updated: loaded again at the next run, whatever
        # happens below
        state.names = None
        state.pending, state.pending_signatures = set(), {}
        session.rollback()
        try:
            record_run(
                session,
                kind,
                now,
                time.monotonic() - started,
                _cpu_time() - cpu,
                error=repr(e)[:2000],
                run_id=run_id,
            )
        except Exception:
            log.exception('Link suggestions: the failed run could not be recorded')
            session.rollback()
        raise
    record_run(
        session,
        kind,
        now,
        time.monotonic() - started,
        _cpu_time() - cpu,
        counts,
        run_id=run_id,
    )
    session.commit()
    log.info(
        'Link suggestions: %s run, %d locales, %d suggestions (%d before), %.1f s',
        kind,
        counts.locales,
        counts.added,
        counts.removed,
        time.monotonic() - started,
    )
    return kind
