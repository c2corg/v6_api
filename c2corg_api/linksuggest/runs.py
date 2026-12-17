"""The runs of the job: keep the suggestions of the collaborative texts up to date.

- The full run (at the first start, when the rules changed (`RULES_VERSION`),
  and monthly, a safety net): the capitalization rates of all the texts, then
  every locale analysed (15 minutes on production).
- The incremental run (every 10 minutes): the documents edited or associated
  since the last run, the texts naming a target renamed or moved, and the
  texts of a name whose level the feedback changed (set aside, to check, put
  back). The index stays in memory between the runs (`State`); at a start, it
  is loaded (11 s) and compared with the signatures stored at the last run.

The functions take a SQLAlchemy session; each batch of locales is committed.

Each locale analysed has its suggestions replaced; what became of the old ones
is recorded as decisions:

- a link to add now written by a contributor: `linked_by_contributor`;
- a link applied by a moderator, then removed (the job suggests it again):
  the decision gets `reverted_at`, and the pair is not suggested again.

The feedback, read at each run: a pair dismissed or reverted is never
suggested again; a name often dismissed goes down to `check`, then is set
aside; a moderator's override wins. See docs/link-suggestions.md.
"""

import logging
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import bindparam, delete, func, insert, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from c2corg_api.linksuggest import load
from c2corg_api.linksuggest.analyse import (
    ADD,
    BLOCK,
    CHECK,
    RULES_VERSION,
    analyse_locale,
)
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
# the feedback per name (decisions on links to add)
CHECK_MIN_DECISIONS, CHECK_DISMISSED = 5, 0.5
BLOCK_MIN_DECISIONS, BLOCK_DISMISSED = 10, 0.8
# a moderator's override of a name
ALLOW = 'allow'
OVERRIDES = (BLOCK, CHECK, ALLOW)

# the locales written at once
WRITE_BATCH = 500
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

    index: object = None
    cap_rates: dict = field(default_factory=dict)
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
    # the same pairs, applied by a moderator, still linked: {pair: decision id}
    applied: dict = field(default_factory=dict)
    # the pairs a moderator corrected (linked to another document instead):
    # {pair suggested: pair linked}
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


def read_feedback(session):
    """Read the feedback of the decisions and the moderators' overrides."""
    decisions = _TABLES['decisions'].c
    feedback = Feedback()
    dismissed = func.count().filter(decisions.outcome == DISMISSED)
    rows = session.execute(
        select(decisions.key, func.count(), dismissed)
        .where(decisions.action == ADD)
        .group_by(decisions.key)
    )
    for key, total, n_dismissed in rows:
        share = n_dismissed / total
        if total >= BLOCK_MIN_DECISIONS and share >= BLOCK_DISMISSED:
            feedback.key_levels[key] = BLOCK
        elif total >= CHECK_MIN_DECISIONS and share > CHECK_DISMISSED:
            feedback.key_levels[key] = CHECK
    overrides = _TABLES['overrides'].c
    for key, action in session.execute(select(overrides.key, overrides.action)):
        if action == ALLOW:
            feedback.key_levels.pop(key, None)
        else:
            feedback.key_levels[key] = action
    rows = session.execute(
        select(
            decisions.id,
            decisions.document_id,
            decisions.lang,
            decisions.action,
            decisions.target_id,
            decisions.corrected_target_id,
            decisions.outcome,
            decisions.reverted_at,
        )
    )
    for id_, doc_id, lang, action, target, corrected, outcome, reverted_at in rows:
        decision = (doc_id, lang, action, target, corrected, outcome, reverted_at)
        feedback.excluded |= excluded_pairs(*decision)
        if outcome not in (APPLIED, CORRECTED) or reverted_at is not None:
            continue
        pair = (doc_id, lang, action, target)
        if outcome == CORRECTED and corrected is not None:
            # linked to another document: reverted when that link goes
            feedback.corrections[pair] = (doc_id, lang, action, corrected)
            pair = (doc_id, lang, action, corrected)
        feedback.applied[pair] = id_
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
        'mentions': s.mentions,
    }


def analyse(state, feedback, locales):
    """Analyse locales: yield (doc_id, lang, version, rows, linked ids, reverted).

    reverted: the decisions of the pairs applied, then unlinked (suggested again).
    """
    for doc_id, doc_type, lang, version, fields in locales:
        # the fields in the order of the page
        ordered = {f: fields[f] for f in _FIELD_ORDER if f in fields}
        suggestions = analyse_locale(
            state.index,
            state.cap_rates,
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
            instead = feedback.corrections.get(pair)
            if instead in feedback.applied and instead[3] not in linked:
                # suggested again as before its correction, the document linked
                # instead no more: the correction reverted (its words may not
                # name that document)
                reverted.append(feedback.applied.pop(instead))
                feedback.excluded.add(instead)
            if pair in feedback.excluded or pair in seen:
                continue
            seen.add(pair)
            if pair in feedback.applied:
                # applied, and no more linked: reverted, not suggested again
                reverted.append(feedback.applied.pop(pair))
                feedback.excluded.add(pair)
                continue
            rows.append(_row(doc_id, lang, version, s))
        yield doc_id, lang, version, rows, linked, reverted


_FIELD_ORDER = [f for fields in TEXT_FIELDS.values() for f in fields]


def write(session, analysed, now, counts):
    """Replace the suggestions of the locales analysed, in batches.

    The links to add that a contributor wrote since are recorded as such.
    """
    batch = []
    for item in analysed:
        batch.append(item)
        if len(batch) >= WRITE_BATCH:
            _write_batch(session, batch, now, counts)
            batch = []
    if batch:
        _write_batch(session, batch, now, counts)


def _write_batch(session, batch, now, counts):
    suggestions = _TABLES['suggestions']
    s = suggestions.c
    keys = [(doc_id, lang) for doc_id, lang, *_ in batch]
    linked = {(doc_id, lang): ids for doc_id, lang, _, _, ids, _ in batch}
    with _transaction(session):
        lock_decisions(session)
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
            for doc_id, lang, action, target_id, current, key, rule, level, matched in (
                old
            )
            if action == ADD and target_id in linked[(doc_id, lang)]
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
                for d, lang, v, *_ in batch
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
    """Follow the decisions written since the feedback was read (under the lock).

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
    """Replace the capitalization rates; return {key: rate}."""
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
    return {r['key']: cap_rate(r['capitalized'], r['total']) for r in rows}


def read_cap_rates(session):
    c = _TABLES['cap_rates'].c
    return {
        key: cap_rate(capitalized, total)
        for key, capitalized, total in session.execute(
            select(c.key, c.capitalized, c.total)
        )
    }


def signatures(index, ids=None):
    """Return {id: signature} of the targets of the index (all, or `ids`)."""
    ids = index.targets if ids is None else ids
    return {
        i: load.signature(index.targets[i], index.point(i))
        for i in ids
        if i in index.targets
    }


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


def read_signatures(session):
    c = _TABLES['targets'].c
    return dict(session.execute(select(c.document_id, c.signature)).all())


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
    state.index = load.load_index(session)
    log.info('Link suggestions: index of %d targets loaded', len(state.index))
    counts = new_counts()
    for fields in load.read_all_texts(session):
        for t in fields.values():
            count_capitalized(state.index, t, counts)
    state.cap_rates = write_cap_rates(session, counts)
    log.info('Link suggestions: %d capitalization rates', len(state.cap_rates))
    feedback = read_feedback(session)
    result = Counts()
    write(session, analyse(state, feedback, load.read_locales(session)), now, result)
    _forget_not_analysed(session, now)
    write_signatures(session, signatures(state.index))
    write_key_levels(session, feedback.key_levels)
    state.since = now
    # the counts and batches gone: the process keeps the index only
    del counts, feedback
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


def changed_targets(session, state, edited, stored=None):
    """Refresh the edited targets; return the documents to analyse around them.

    stored: the signatures stored ({id: signature}): at a start, every target
    is compared with them, not only the edited ones.
    """
    index = state.index
    if stored is not None:
        current = signatures(index)
        changed = {
            i for i in current.keys() | stored.keys() if current.get(i) != stored.get(i)
        }
        old = {}
    else:
        candidates = {
            i
            for i in edited
            if index.types.get(i) in ('w', 'r') or i not in index.types
        }
        old = {i: index.targets.get(i) for i in candidates}
        before = signatures(index, candidates)
        # read once: compared with what the index had (another read could see a
        # later move, then compared with itself at the next run)
        load.refresh_documents(session, index, edited)
        load.refresh_targets(session, index, candidates)
        current = signatures(index, candidates)
        changed = {i for i in candidates if current.get(i) != before.get(i)}
    if not changed:
        return set(), {}
    words = search_words(
        *(old.get(i) for i in changed), *(index.targets.get(i) for i in changed)
    )
    documents = documents_naming(session, words) | documents_suggesting(
        session, changed
    )
    # the documents associated with them (the associated mode)
    for i in changed:
        documents |= set(index.neighbours(i, hops=1))
    return documents, {i: current[i] for i in changed if i in current} | {
        i: None for i in changed if i not in current
    }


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
    documents = {
        d
        for d in edited | around | state.pending | documents_of_levels(session, levels)
        if state.index.types.get(d) in SOURCE_TYPES
    }
    # an association changes the analysis of both ends
    for d in list(edited):
        documents |= {
            n
            for n in state.index.neighbours(d, hops=1)
            if state.index.types.get(n) in SOURCE_TYPES
        }
    result = Counts()
    if levels:
        # until the run is done: a run stopped in its batches is done again
        write_key_levels(session, dict.fromkeys(levels, PENDING), keys=levels)
    if documents:
        locales = load.read_locales(session, ids=documents)
        write(session, analyse(state, feedback, locales), now, result)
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
    """Load the index at the start of a process, and see the targets changed since.

    Return the documents to analyse around them (and their signatures).
    """
    state.index = load.load_index(session)
    state.cap_rates = read_cap_rates(session)
    return changed_targets(session, state, set(), stored=read_signatures(session))


def last_runs(session):
    """Return the last full run done (start, rules version), and the last start."""
    r = _TABLES['runs'].c
    done = r.error.is_(None)
    last_full = session.execute(
        select(r.started_at, r.rules_version)
        .where(done, r.kind == FULL)
        .order_by(r.started_at.desc())
        .limit(1)
    ).first()
    last = session.execute(select(func.max(r.started_at)).where(done)).scalar()
    return last_full, last


def full_run_due(last_full, now):
    """Tell whether a full run is due.

    At the first start, when the rules changed since the last one, or a month
    after it.
    """
    return (
        last_full is None
        or last_full.rules_version != RULES_VERSION
        or now - last_full.started_at >= FULL_EVERY
    )


def record_run(session, kind, started_at, duration, cpu, counts=None, error=None):
    counts = counts or Counts()
    with _transaction(session):
        session.execute(
            insert(_TABLES['runs']).values(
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
        )


def run(session, state, now=None):
    """Run what is due: the full run, or the incremental; return its kind."""
    now = now or datetime.now(UTC)
    last_full, last = last_runs(session)
    kind = FULL if full_run_due(last_full, now) else INCREMENTAL
    started, cpu = time.monotonic(), time.process_time()
    try:
        if kind == FULL:
            counts = full_run(session, state, now)
        else:
            if state.index is None:
                state.since = last
                documents, changed = start(session, state)
                # analysed with the edits since the last run (below), their
                # signatures stored after them
                state.pending = documents
                state.pending_signatures = changed
            counts = incremental_run(session, state, now)
    except Exception as e:
        # the index may be half updated: loaded again at the next run, whatever
        # happens below
        state.index = None
        state.pending, state.pending_signatures = set(), {}
        session.rollback()
        try:
            record_run(
                session,
                kind,
                now,
                time.monotonic() - started,
                time.process_time() - cpu,
                error=repr(e)[:2000],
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
        time.process_time() - cpu,
        counts,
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
