"""The suggestions of internal links, for the moderators (c2corg_api.linksuggest).

The job keeps guidebook.link_suggestions: in the texts of the collaborative
documents, the names of waypoints and routes without a link (add), the
documents linked twice (remove), the links probably meant for another
document (retarget). The moderators list them by text, see those of a
document with its texts (to apply them in the editor), dismiss them, set how
a name is suggested, and read the measures of the rules. See
docs/link-suggestions.md.
"""

import re
from bisect import bisect_left
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, tuple_
from sqlalchemy.orm.exc import StaleDataError

from c2corg_api.httpexceptions import HTTPConflict
from c2corg_api.linksuggest import load, matching
from c2corg_api.linksuggest.analyse import ADD, BLOCK, CHECK, HIGH
from c2corg_api.linksuggest.comments import UNDO, comment
from c2corg_api.linksuggest.names import (
    NOT_TEXT_RE,
    SOURCE_TYPES,
    TARGET_TYPES,
    TEXT_FIELDS,
    WIKILINK_RE,
    linked_targets,
    mask,
    not_text_spans,
)
from c2corg_api.linksuggest.runs import (
    _FIELD_ORDER,
    ALLOW,
    BLOCK_DISMISSED,
    BLOCK_MIN_DECISIONS,
    CHECK_DISMISSED,
    CHECK_MIN_DECISIONS,
    _analysed,
    lock_decisions,
    mark_level,
    name_levels,
    read_cap_rates,
    read_feedback,
)
from c2corg_api.models import DBSession
from c2corg_api.models.area import Area
from c2corg_api.models.area_association import AreaAssociation
from c2corg_api.models.cache_version import update_cache_version
from c2corg_api.models.common.attributes import area_types, default_langs
from c2corg_api.models.document import Document, DocumentLocale
from c2corg_api.models.document_history import DocumentVersion
from c2corg_api.models.feed import update_feed_document_update
from c2corg_api.models.link_suggestion import (
    APPLIED,
    AUTOMATIC,
    CORRECTED,
    DISMISSED,
    LINKED_BY_CONTRIBUTOR,
    REASONS,
    LinkSuggestion,
    LinkSuggestionDecision,
    LinkSuggestionKeyLevel,
    LinkSuggestionKeyOverride,
    LinkSuggestionRun,
)
from c2corg_api.models.waypoint import Waypoint
from c2corg_api.schemas.base import Schema, body_validator
from c2corg_api.schemas.types import FiniteFloat, Int, OneOf, Seq, Str
from c2corg_api.search.notify_sync import notify_es_syncer
from c2corg_api.views.document import update_version
from c2corg_api.views.document_links import collaborative
from c2corg_api.views.image_embeds import (
    LIMIT_DEFAULT,
    LIMIT_MAX,
    document_locales,
    title_fields,
)
from c2corg_api.views.resource import write
from c2corg_api.web.responses.link_suggestions import (
    LinkSuggestionDismissed,
    LinkSuggestionName,
    LinkSuggestionsApplied,
    LinkSuggestionsMatched,
    LinkSuggestionUndone,
)

ACTIONS = ('add', 'remove', 'retarget')
LEVELS = (HIGH, CHECK)
# the characters shown around a suggestion in the list
EXCERPT_CHARS = 60
# the period of the measures by default, in days
STATS_DAYS = 90
# a rule may be applied automatically after so many decisions, by so many
# moderators, in the period, none dismissed nor reverted (docs/link-suggestions.md)
AUTOMATIC_MIN_DECISIONS = 300
AUTOMATIC_MIN_MODERATORS = 3
# the names listed in the measures: the most dismissed
NAMES_MAX = 50
RUNS_MAX = 10
# the ranges listed for the area filter
RANGES_MAX = 200


def _in_area(area_id):
    return select(AreaAssociation.document_id).where(AreaAssociation.area_id == area_id)


def _conditions(validated, with_area=True):
    s = LinkSuggestion
    conditions = []
    for key, column in (
        ('level', s.level),
        ('rule', s.rule),
        ('action', s.action),
        ('lang', s.lang),
    ):
        if validated.get(key):
            conditions.append(column == validated[key])
    if validated.get('doc_type'):
        conditions.append(
            s.document_id.in_(
                select(Document.document_id).where(
                    Document.type == validated['doc_type']
                )
            )
        )
    if with_area and validated.get('area'):
        conditions.append(s.document_id.in_(_in_area(validated['area'])))
    return conditions


def excerpt(text, start, end, chars=EXCERPT_CHARS):
    """Return the text around a position, the words cut at the ends marked."""
    if text is None:
        return None
    before = max(0, start - chars)
    after = min(len(text), end + chars)
    result = text[before:after].replace('\n', ' ')
    return ('…' if before else '') + result + ('…' if after < len(text) else '')


def _texts(keys):
    """Return {(document_id, lang): (version, {field: text})} of locales."""
    ids = {doc_id for doc_id, _ in keys}
    return {
        (doc_id, lang): (version, fields)
        for doc_id, _, lang, version, fields in load.read_locales(DBSession, ids=ids)
        if (doc_id, lang) in keys
    }


def _suggestion(row, texts, titles, with_excerpt=True):
    version, fields = texts.get((row.document_id, row.lang), (None, {}))
    result = {
        'id': row.id,
        'action': row.action,
        'field': row.field,
        'start': row.start_pos,
        'end': row.end_pos,
        'matched': row.matched,
        'key': row.key,
        'rule': row.rule,
        'level': row.level,
        'associated': row.associated,
        'distance_km': row.distance_km,
        'capitalized': row.capitalized,
        'mentions': row.mentions,
        'target': _titled(row.target_id, titles),
        'current_target': (
            _titled(row.current_target_id, titles) if row.current_target_id else None
        ),
        # the text changed since the analysis: the positions may be wrong
        'stale': version != row.locale_version,
    }
    if with_excerpt:
        result['excerpt'] = excerpt(fields.get(row.field), row.start_pos, row.end_pos)
    return result


def _titled(document_id, titles):
    document_type, locales, areas, waypoint_types = titles
    return {
        'document_id': document_id,
        'document_type': document_type.get(document_id),
        **title_fields(locales, document_id),
        'waypoint_type': waypoint_types.get(document_id),
        'areas': areas.get(document_id, []),
    }


def _titles(ids):
    """Return the types, titles, areas and waypoint types (for _titled)."""
    ids = {i for i in ids if i}
    types = dict(
        DBSession.execute(
            select(Document.document_id, Document.type).where(
                Document.document_id.in_(list(ids))
            )
        ).all()
    )
    # a hut, a summit, an access...: the icon and the kind of a waypoint to link
    waypoint_types = dict(
        DBSession.execute(
            select(Waypoint.document_id, Waypoint.waypoint_type).where(
                Waypoint.document_id.in_([i for i in ids if types.get(i) == 'w'])
            )
        ).all()
    )
    rows = (
        DBSession.execute(
            select(AreaAssociation.document_id, Area.document_id, Area.area_type)
            .join(Area, Area.document_id == AreaAssociation.area_id)
            .where(AreaAssociation.document_id.in_(list(ids)))
        ).all()
        if ids
        else []
    )
    area_titles = document_locales({area_id for _, area_id, _ in rows})
    order = {area_type: i for i, area_type in enumerate(area_types)}
    areas = {}
    for document_id, area_id, area_type in sorted(
        rows, key=lambda r: (order.get(r[2], len(order)), r[1])
    ):
        areas.setdefault(document_id, []).append(
            {
                'document_id': area_id,
                'area_type': area_type,
                'title': area_titles.get(area_id, (None, None))[0],
            }
        )
    return types, document_locales(ids), areas, waypoint_types


def _ranges(validated):
    """Return the ranges of the texts with suggestions, the most texts first."""
    s = LinkSuggestion
    texts = (
        select(s.document_id, s.lang)
        .where(*_conditions(validated, with_area=False))
        .distinct()
        .subquery()
    )
    return [
        {'document_id': area_id, 'title': title, 'texts': count}
        for area_id, title, count in count_by_range(texts)
    ]


def count_by_range(rows):
    """Return the ranges of a subquery's documents: (id, title, rows), most first."""
    counts = DBSession.execute(
        select(Area.document_id, func.count())
        .select_from(rows)
        .join(AreaAssociation, AreaAssociation.document_id == rows.c.document_id)
        .join(Area, Area.document_id == AreaAssociation.area_id)
        .where(Area.area_type == 'range')
        .group_by(Area.document_id)
        .order_by(func.count().desc(), Area.document_id)
        .limit(RANGES_MAX)
    ).all()
    titles = document_locales({area_id for area_id, _ in counts})
    return [
        (area_id, titles.get(area_id, (None, None))[0], count)
        for area_id, count in counts
    ]


def list_link_suggestions(validated):
    """List the suggestions by locale (text), the most suggestions first."""
    s = LinkSuggestion
    conditions = _conditions(validated)
    offset = validated.get('offset') or 0
    limit = min(validated.get('limit') or LIMIT_DEFAULT, LIMIT_MAX)
    counts = {
        level: count
        for level, count in DBSession.execute(
            select(s.level, func.count()).where(*conditions).group_by(s.level)
        )
    }
    locales = (
        select(s.document_id, s.lang, func.count().label('n'))
        .where(*conditions)
        .group_by(s.document_id, s.lang)
    )
    total = DBSession.execute(
        select(func.count()).select_from(locales.subquery())
    ).scalar()
    keys = [
        (doc_id, lang)
        for doc_id, lang, _ in DBSession.execute(
            locales.order_by(func.count().desc(), s.document_id, s.lang)
            .offset(offset)
            .limit(limit)
        )
    ]
    rows = []
    if keys:
        rows = (
            DBSession.execute(
                select(s)
                .where(tuple_(s.document_id, s.lang).in_(keys), *conditions)
                .order_by(s.field, s.start_pos)
            )
            .scalars()
            .all()
        )
    texts = _texts(set(keys))
    titles = _titles(
        {d for d, _ in keys}
        | {r.target_id for r in rows}
        | {r.current_target_id for r in rows}
    )
    by_locale = {key: [] for key in keys}
    for row in rows:
        by_locale[(row.document_id, row.lang)].append(_suggestion(row, texts, titles))
    return {
        'total': total,
        'ranges': _ranges(validated) if not offset else None,
        'counts': {level: counts.get(level, 0) for level in LEVELS},
        'locales': [
            {
                'document': _titled(doc_id, titles),
                'lang': lang,
                'version': texts.get((doc_id, lang), (None,))[0],
                'suggestions': suggestions,
            }
            for (doc_id, lang), suggestions in by_locale.items()
        ],
    }


def read_link_suggestions(request):
    """List the suggestions of internal links, by text (moderation)."""
    # GET /documents/link-suggestions?level=&rule=&action=&doc_type=&lang=
    # &area=&offset=&limit=
    return list_link_suggestions(request.validated)


def list_document_link_suggestions(document_id):
    """Return the suggestions of a document, with its texts (to edit inline)."""
    s = LinkSuggestion
    rows = (
        DBSession.execute(
            select(s)
            .where(s.document_id == document_id)
            .order_by(s.lang, s.field, s.start_pos)
        )
        .scalars()
        .all()
    )
    texts = _texts({(r.document_id, r.lang) for r in rows})
    titles = _titles(
        {document_id}
        | {r.target_id for r in rows}
        | {r.current_target_id for r in rows}
    )
    locales = {}
    for row in rows:
        locale = locales.get(row.lang)
        if locale is None:
            version, fields = texts.get((document_id, row.lang), (None, {}))
            locale = locales[row.lang] = {
                'lang': row.lang,
                'version': version,
                'fields': fields,
                'suggestions': [],
            }
        locale['suggestions'].append(
            _suggestion(row, texts, titles, with_excerpt=False)
        )
    return {
        'document': _titled(document_id, titles),
        'locales': list(locales.values()),
    }


def read_document_link_suggestions(request):
    """Return the suggestions of internal links of a document, with its texts."""
    # GET /documents/link-suggestions/{id}
    return list_document_link_suggestions(request.validated['id'])


class DismissSchema(Schema):
    id: Int
    reason: OneOf(list(REASONS)) = None


def _validate_suggestion(request, **kwargs):
    """Check that the suggestion is open."""
    suggestion_id = request.validated.get('id')
    if (
        suggestion_id is not None
        and DBSession.get(LinkSuggestion, suggestion_id) is None
    ):
        request.errors.add('body', 'id', 'not an open suggestion')


def decision_of(suggestion, outcome, user_id, reason=None, text=None):
    """Return the decision recording what became of a suggestion."""
    return LinkSuggestionDecision(
        document_id=suggestion.document_id,
        lang=suggestion.lang,
        action=suggestion.action,
        target_id=suggestion.target_id,
        current_target_id=suggestion.current_target_id,
        key=suggestion.key,
        rule=suggestion.rule,
        level=suggestion.level,
        matched=suggestion.matched,
        excerpt=(excerpt(text, suggestion.start_pos, suggestion.end_pos) or '')[:300]
        or None,
        outcome=outcome,
        reason=reason,
        user_id=user_id,
        restore=restore_of(suggestion),
    )


def restore_of(suggestion):
    """Return what puts a suggestion back, when its decision is undone."""
    return {
        'field': suggestion.field,
        'start': suggestion.start_pos,
        'end': suggestion.end_pos,
        'associated': suggestion.associated,
        'distance_km': suggestion.distance_km,
        'capitalized': suggestion.capitalized,
        'mentions': suggestion.mentions,
        'locale_version': suggestion.locale_version,
        # its locale: one deleted and written again starts at version 1 again
        'locale': DBSession.execute(
            select(DocumentLocale.id).where(
                DocumentLocale.document_id == suggestion.document_id,
                DocumentLocale.lang == suggestion.lang,
            )
        ).scalar(),
    }


@write(
    validators=[body_validator(DismissSchema), _validate_suggestion],
    permission='moderator',
    json=True,
)
def dismiss_link_suggestion(request):
    """Dismiss a suggestion: the pair is not suggested again."""
    # `POST` `/documents/link-suggestions/dismiss` {'id': 1, 'reason': ...}
    lock_decisions(DBSession)
    suggestion = DBSession.get(LinkSuggestion, request.validated['id'])
    if suggestion is None:
        # replaced by a run meanwhile: the list is to load again
        raise HTTPConflict('The suggestion changed, load the list again.')
    texts = _texts({(suggestion.document_id, suggestion.lang)})
    _, fields = texts.get((suggestion.document_id, suggestion.lang), (None, {}))
    already = DBSession.execute(
        select(LinkSuggestionDecision.id).where(
            LinkSuggestionDecision.document_id == suggestion.document_id,
            LinkSuggestionDecision.lang == suggestion.lang,
            LinkSuggestionDecision.action == suggestion.action,
            LinkSuggestionDecision.target_id == suggestion.target_id,
            LinkSuggestionDecision.outcome == DISMISSED,
        )
    ).first()
    if already is None:
        decision = decision_of(
            suggestion,
            DISMISSED,
            request.authenticated_userid,
            reason=request.validated.get('reason'),
            text=fields.get(suggestion.field),
        )
        DBSession.add(decision)
    DBSession.delete(suggestion)
    DBSession.flush()
    return {
        'id': request.validated['id'],
        'outcome': DISMISSED,
        # to undo it (none: dismissed before)
        'decision': None if already is not None else decision.id,
    }


class NameSchema(Schema):
    key: Str(max_length=250, min_length=1)
    # None: as the decisions say
    action: OneOf([BLOCK, CHECK, ALLOW]) = None


@write(
    validators=[body_validator(NameSchema)],
    permission='moderator',
    json=True,
)
def set_link_suggestion_name(request):
    """Set how a name is suggested: set aside, to check, allowed (or as decided)."""
    # `POST` `/documents/link-suggestions/name` {'key': 'refuge', 'action': 'block'}
    key = request.validated['key']
    action = request.validated.get('action')
    lock_decisions(DBSession)
    override = DBSession.get(LinkSuggestionKeyOverride, key)
    if action is None:
        if override is not None:
            DBSession.delete(override)
    else:
        if override is None:
            override = LinkSuggestionKeyOverride(key=key)
            DBSession.add(override)
        override.action = action
        override.user_id = request.authenticated_userid
        override.set_at = datetime.now(UTC)
    if action == BLOCK:
        # set aside at once (the job does not suggest it again)
        DBSession.execute(
            LinkSuggestion.__table__.delete().where(
                LinkSuggestion.key == key, LinkSuggestion.action == 'add'
            )
        )
        mark_level(DBSession, key, BLOCK)
    elif action == CHECK:
        DBSession.execute(
            LinkSuggestion.__table__.update()
            .where(LinkSuggestion.key == key, LinkSuggestion.action == 'add')
            .values(level=CHECK)
        )
        mark_level(DBSession, key, CHECK)
    DBSession.flush()
    return {'key': key, 'action': action}


# the path of a link to a document type, in the texts
LINK_PATHS = {'w': 'waypoints', 'r': 'routes'}
ALL_TEXT_FIELDS = {field for fields in TEXT_FIELDS.values() for field in fields}
# what never goes inside the words of a link
_NOT_IN_WORDS_RE = re.compile(r'[\[\]|\n]')


class ApplyItem(Schema):
    id: Int
    # corrected: another document to link (add, retarget)
    target_id: Int = None
    # corrected: other words, or another mention of the name (add)
    field: Str(max_length=30) = None
    start: Int = None
    end: Int = None


class ApplySchema(Schema):
    document_id: Int
    lang: Str(max_length=2, min_length=2)
    version: Int
    items: Seq(ApplyItem, min_length=1)


def _validate_apply(request, **kwargs):
    """Check the document, the locale and its version, and each suggestion."""
    validated = request.validated
    document_id, lang = validated.get('document_id'), validated.get('lang')
    if document_id is None or lang is None or not validated.get('items'):
        return
    document = DBSession.get(Document, document_id)
    if (
        document is None
        or document.redirects_to
        or not DBSession.execute(
            select(Document.document_id).where(
                Document.document_id == document_id, collaborative(Document)
            )
        ).first()
    ):
        request.errors.add('body', 'document_id', 'not a collaborative document')
        return
    if document.get_locale(lang) is None:
        request.errors.add('body', 'lang', 'no text in this language')
        return
    ids = [item['id'] for item in validated['items']]
    if len(set(ids)) != len(ids):
        request.errors.add('body', 'items', 'a suggestion twice')
    found = {
        row.id: row
        for row in DBSession.execute(
            select(LinkSuggestion).where(LinkSuggestion.id.in_(ids))
        ).scalars()
    }
    for item in validated['items']:
        suggestion = found.get(item['id'])
        if (
            suggestion is None
            or suggestion.document_id != document_id
            or suggestion.lang != lang
        ):
            request.errors.add(
                'body', 'items', f'{item["id"]}: not a suggestion of this text'
            )
            continue
        moved = [item.get(k) is not None for k in ('field', 'start', 'end')]
        if any(moved) and not all(moved):
            request.errors.add('body', 'items', f'{item["id"]}: field, start and end')
        if any(moved) and suggestion.action != 'add':
            request.errors.add('body', 'items', f'{item["id"]}: other words: add only')
        if item.get('target_id') is not None:
            if suggestion.action == 'remove':
                request.errors.add(
                    'body', 'items', f'{item["id"]}: no target to remove'
                )
            if (
                suggestion.action == 'retarget'
                and item['target_id'] == suggestion.current_target_id
            ):
                request.errors.add(
                    'body', 'items', f'{item["id"]}: already linked to it'
                )
            target = DBSession.get(Document, item['target_id'])
            if target is None or target.redirects_to or target.type not in TARGET_TYPES:
                request.errors.add(
                    'body', 'items', f'{item["id"]}: not a waypoint nor a route'
                )
        elif suggestion.action != 'remove':
            # the target suggested, merged since the run (or the undo) wrote it
            target = DBSession.get(Document, suggestion.target_id)
            if target is None or target.redirects_to:
                request.errors.add(
                    'body', 'items', f'{item["id"]}: its document is merged: reload'
                )


def _link(target_type, target_id, words):
    return f'[[{LINK_PATHS[target_type]}/{target_id}|{words}]]'


def _removals(suggestion, locale):
    """Return the edits of a duplicate: every link it removes, kept as words."""
    ranges = suggestion.mentions or [
        [suggestion.field, suggestion.start_pos, suggestion.end_pos]
    ]
    result = []
    for field, start, end in ranges:
        text = getattr(locale, field, None) if field in ALL_TEXT_FIELDS else None
        link = next(
            (
                m
                for m in WIKILINK_RE.finditer(text or '')
                if (m.start(), m.end()) == (start, end)
            ),
            None,
        )
        if link is None or int(link.group('id')) != suggestion.target_id:
            raise HTTPConflict('the text changed: reload it')
        result.append((field, start, end, link.group('label')))
    return result


def _change(suggestion, item, locale, targets):
    """Return ([(field, start, end, new text)], outcome) for a suggestion, or raise."""
    if suggestion.action == 'remove':
        return _removals(suggestion, locale), APPLIED
    corrected = False
    target_id = suggestion.target_id
    if item.get('target_id') is not None and item['target_id'] != target_id:
        target_id, corrected = item['target_id'], True
    field = item.get('field') or suggestion.field
    if field not in ALL_TEXT_FIELDS or not hasattr(locale, field):
        raise HTTPConflict(f'{suggestion.id}: not a text field')
    text = getattr(locale, field)
    start, end = suggestion.start_pos, suggestion.end_pos
    if item.get('start') is not None:
        if (item['field'], item['start'], item['end']) != (
            suggestion.field,
            start,
            end,
        ):
            corrected = True
        start, end = item['start'], item['end']
    if text is None or not 0 <= start < end <= len(text):
        raise HTTPConflict('the text changed: reload it')
    words = text[start:end]
    links = [(m.start(), m.end(), m) for m in WIKILINK_RE.finditer(text)]
    if suggestion.action == 'add':
        if item.get('start') is None and words != suggestion.matched:
            raise HTTPConflict('the text changed: reload it')
        if (
            words != words.strip()
            or _NOT_IN_WORDS_RE.search(words)
            or any(a < end and start < b for a, b, _ in links)
        ):
            raise HTTPConflict(f'{suggestion.id}: not words outside a link')
        new = _link(targets[target_id], target_id, words)
    else:
        link = next((m for a, b, m in links if (a, b) == (start, end)), None)
        if link is None or link.group('label') != suggestion.matched:
            raise HTTPConflict('the text changed: reload it')
        new = _link(targets[target_id], target_id, link.group('label'))
    return [(field, start, end, new)], CORRECTED if corrected else APPLIED


def _write_text(request, document, locale, changes, counts):
    """Write changes {field: [(start, end, new text)]} into a locale: a new version.

    Return (the texts before, the versions {from, to}, the comment, the
    update types).
    """
    lang = locale.lang
    texts_before = {}
    old_versions = document.get_versions()
    for field, field_changes in changes.items():
        field_changes.sort(key=lambda c: c[0])
        for (_, end, *_), (start, *_) in zip(
            field_changes, field_changes[1:], strict=False
        ):
            if start < end:
                raise HTTPConflict('two suggestions on the same words')
        text = texts_before[field] = getattr(locale, field)
        for start, end, new, *_ in reversed(field_changes):
            text = text[:start] + new + text[end:]
        setattr(locale, field, text)
    try:
        DBSession.flush()
    except StaleDataError as e:
        # a contributor saved the text since it was read
        raise HTTPConflict('the text changed: reload it') from e
    update_types, changed_langs = document.get_update_type(old_versions)
    version_from = _last_version(document.document_id, lang)
    text_comment = comment(lang, counts)
    update_version(
        document,
        request.authenticated_userid,
        text_comment,
        update_types,
        changed_langs,
    )
    DBSession.flush()
    versions = {'from': version_from, 'to': _last_version(document.document_id, lang)}
    return texts_before, versions, text_comment, update_types


def _published(request, document, update_types):
    """Publish the version written: the feed, the caches, the search index."""
    update_feed_document_update(document, request.authenticated_userid, update_types)
    update_cache_version(document)
    DBSession.flush()
    notify_es_syncer(request.registry.queue_config)


def _shifts(changes):
    """Return the shifts {field: [(start, end, length added)]} of changes."""
    return {
        field: [(start, end, len(new) - (end - start)) for start, end, new in fc]
        for field, fc in changes.items()
    }


def _follow(suggestions, edits, before, after):
    """Move the suggestions of the version `before` to the version `after`.

    Their positions follow the edits ({field: [(start, end, length added)]});
    one whose words changed stays as it was, stale until the next run.
    """

    def touched(f, a, b):
        return any(c < b and a < e for c, e, _ in edits.get(f, []))

    def moved(f, a):
        return a + sum(d for _, e, d in edits.get(f, []) if e <= a)

    for suggestion in suggestions:
        if suggestion.locale_version != before:
            continue
        if touched(suggestion.field, suggestion.start_pos, suggestion.end_pos):
            continue  # its words changed: stale until the next run
        if suggestion.action == 'remove' and any(
            touched(*m) for m in suggestion.mentions
        ):
            continue  # one of the links to remove changed: stale
        shift = moved(suggestion.field, suggestion.start_pos) - suggestion.start_pos
        suggestion.start_pos += shift
        suggestion.end_pos += shift
        # the other mentions of a name, but those now in a link written
        suggestion.mentions = [
            [f, moved(f, a), b + moved(f, a) - a]
            for f, a, b in suggestion.mentions
            if not touched(f, a, b)
        ]
        suggestion.locale_version = after


def _others(document_id, lang, done=()):
    """Return the suggestions of a locale, but those done."""
    query = select(LinkSuggestion).where(
        LinkSuggestion.document_id == document_id, LinkSuggestion.lang == lang
    )
    if done:
        query = query.where(LinkSuggestion.id.not_in(done))
    return DBSession.execute(query).scalars().all()


def _answer(document_id, lang, suggestions):
    """Return the suggestions given, with the titles of their documents."""
    texts = _texts({(document_id, lang)})
    titles = _titles(
        {document_id}
        | {r.target_id for r in suggestions}
        | {r.current_target_id for r in suggestions}
    )
    return [_suggestion(r, texts, titles) for r in suggestions]


@write(
    validators=[body_validator(ApplySchema), _validate_apply],
    permission='moderator',
    json=True,
)
def apply_link_suggestions(request):
    """Write suggestions into a text: a new version of its locale."""
    # `POST` `/documents/link-suggestions/apply`
    # {'document_id': 1, 'lang': 'fr', 'version': 3, 'items': [{'id': 7}, ...]}
    validated = request.validated
    document = DBSession.get(Document, validated['document_id'])
    lang = validated['lang']
    locale = document.get_locale(lang)
    if locale.version != validated['version']:
        raise HTTPConflict('the text changed: reload it')
    items = {item['id']: item for item in validated['items']}
    # no run replaces them until the commit
    lock_decisions(DBSession)
    suggestions = (
        DBSession.execute(select(LinkSuggestion).where(LinkSuggestion.id.in_(items)))
        .scalars()
        .all()
    )
    if {s.id for s in suggestions} != set(items):
        raise HTTPConflict('a suggestion was replaced: reload the text')
    if any(s.locale_version != locale.version for s in suggestions):
        raise HTTPConflict('a suggestion is not up to date: wait for the next run')
    targets = dict(
        DBSession.execute(
            select(Document.document_id, Document.type).where(
                Document.document_id.in_(
                    {s.target_id for s in suggestions}
                    | {i['target_id'] for i in items.values() if i.get('target_id')}
                )
            )
        ).all()
    )

    # the changes, by field; never two on the same words
    changes = {}
    outcomes = {}
    written = {}
    for suggestion in suggestions:
        edits, outcomes[suggestion.id] = _change(
            suggestion, items[suggestion.id], locale, targets
        )
        for field, start, end, new in edits:
            changes.setdefault(field, []).append((start, end, new))
        if suggestion.action != 'remove':
            # the link written, to undo it: its field and words (a retarget:
            # and the link replaced, with its language or section)
            field, start, end, _ = edits[0]
            original = getattr(locale, field)[start:end]
            written[suggestion.id] = (
                [field, original]
                if suggestion.action == 'add'
                else [field, suggestion.matched, original]
            )

    # the links written or removed, by action
    counts = {}
    for suggestion in suggestions:
        n = len(suggestion.mentions or [0]) if suggestion.action == 'remove' else 1
        counts[suggestion.action] = counts.get(suggestion.action, 0) + n
    user_id = request.authenticated_userid
    before = locale.version
    texts_before, versions, text_comment, update_types = _write_text(
        request, document, locale, changes, counts
    )
    _carry(locale, before, changes, texts_before)

    applied = corrected = 0
    decisions = []
    for suggestion in suggestions:
        outcome = outcomes[suggestion.id]
        decision = decision_of(
            suggestion,
            outcome,
            user_id,
            text=texts_before.get(
                suggestion.field, getattr(locale, suggestion.field, None)
            ),
        )
        decision.version_id = versions['to']
        if suggestion.id in written:
            decision.restore = {
                **decision.restore,
                'link': written[suggestion.id],
                'after': locale.version,
            }
        if outcome == CORRECTED:
            corrected += 1
            # the target as suggested stays: the one linked instead apart
            target_id = items[suggestion.id].get('target_id')
            if target_id is not None and target_id != suggestion.target_id:
                decision.corrected_target_id = target_id
        else:
            applied += 1
        DBSession.add(decision)
        decisions.append((suggestion.id, decision))
        DBSession.delete(suggestion)

    # the rest of the text stays usable: its positions follow the new text
    remaining = _others(document.document_id, lang, set(items))
    # the documents linked by this apply: an ADD to one of them is done, a
    # retarget to one would link it twice (stale until the next run)
    linked_now = {
        items[s.id].get('target_id') or s.target_id
        for s in suggestions
        if s.action != 'remove'
    }
    for suggestion in list(remaining):
        if (
            suggestion.locale_version == validated['version']
            and suggestion.target_id in linked_now
            and suggestion.action == 'add'
        ):
            remaining.remove(suggestion)
            DBSession.delete(suggestion)
    _follow(
        [s for s in remaining if s.target_id not in linked_now],
        _shifts(changes),
        validated['version'],
        locale.version,
    )
    _published(request, document, update_types)
    return {
        'document_id': document.document_id,
        'lang': lang,
        'version': locale.version,
        'versions': versions,
        'comment': text_comment,
        'applied': applied,
        'corrected': corrected,
        'decisions': [
            {'suggestion': suggestion_id, 'decision': decision.id}
            for suggestion_id, decision in decisions
        ],
        'suggestions': _answer(document.document_id, lang, remaining),
    }


class UndoSchema(Schema):
    decision: Int
    # an apply undone: the version of the text the moderator saw
    version: Int = None


def _validate_undo(request, **kwargs):
    """Check that the decision is the moderator's own, and can be undone."""
    decision_id = request.validated.get('decision')
    if decision_id is None:
        return
    decision = DBSession.get(LinkSuggestionDecision, decision_id)
    if (
        decision is None
        or decision.user_id != request.authenticated_userid
        or decision.outcome not in (APPLIED, CORRECTED, DISMISSED)
        or decision.restore is None
        or decision.reverted_at is not None
    ):
        request.errors.add('body', 'decision', 'not a decision of yours to undo')
        return
    if decision.outcome != DISMISSED:
        if 'link' not in decision.restore:
            request.errors.add(
                'body', 'decision', 'links removed: undo it from the history'
            )
        if request.validated.get('version') is None:
            request.errors.add('body', 'version', 'the version of the text')


def _in_plain_text(text):
    """Return the test of a place of a text: out of what the analysis blanks.

    A link (wikilink or Markdown), a URL, an image, code or a quote.
    """
    spans = not_text_spans(text)
    starts = [start for start, _ in spans]

    def test(start, end):
        # the last one starting before the end of the place
        i = bisect_left(starts, end) - 1
        return i < 0 or spans[i][1] <= start

    return test


def _words_at(text, words, near):
    """Return the place of these words in plain text, the nearest to `near`.

    Not in a link (wikilink or Markdown), a URL, an image, code or a quote: what
    the analysis does not read either.
    """
    plain = _in_plain_text(text)
    found = []
    start = text.find(words)
    while start >= 0:
        end = start + len(words)
        if (
            not (start and text[start - 1].isalnum())
            and not (end < len(text) and text[end].isalnum())
            and plain(start, end)
        ):
            found.append((abs(start - near), start, end))
        start = text.find(words, start + 1)
    return min(found)[1:] if found else None


def _plain_links(text):
    """Return the wikilinks of a text, not those in code.

    Nor in other markup the analysis does not read.
    """
    masked = [
        (m.start(), m.end())
        for m in NOT_TEXT_RE.finditer(text)
        if not m.group().startswith('[[')
    ]
    return [
        m
        for m in WIKILINK_RE.finditer(text)
        if not any(a <= m.start() and m.end() <= b for a, b in masked)
    ]


def _level_now(decision):
    """Return the level of a suggestion put back, as the name is set now.

    A moderator may have set the name aside or lowered it since the decision
    (an add): None when set aside, else the level to check, or as it was.
    """
    if decision.action != 'add':
        return decision.level
    override = DBSession.get(LinkSuggestionKeyOverride, decision.key)
    if override is not None:
        level = None if override.action == ALLOW else override.action
    else:
        # as the feedback set it at the last run, or a moderator since
        level = DBSession.execute(
            select(LinkSuggestionKeyLevel.level).where(
                LinkSuggestionKeyLevel.key == decision.key
            )
        ).scalar_one_or_none()
    if level == BLOCK:
        return None
    return CHECK if level == CHECK else decision.level


def _carry(locale, before, changes, texts_before):
    """Carry the links applied on the text at `before` to the version now.

    The version now is written by an apply or an undo: a link applied stays
    to undo unless that write touched a link like it (same document, same
    words), maybe its own (a duplicate removed). An edit by anyone else
    breaks the chain: undo refuses then, the link found may be a
    contributor's at the same words.
    """
    d = LinkSuggestionDecision
    for decision in DBSession.execute(
        select(d).where(
            d.document_id == locale.document_id,
            d.lang == locale.lang,
            d.outcome.in_((APPLIED, CORRECTED)),
            d.reverted_at.is_(None),
            d.restore.is_not(None),
        )
    ).scalars():
        restore = decision.restore
        if 'link' not in restore or restore.get('after') != before:
            continue
        field, words = restore['link'][:2]
        linked = decision.corrected_target_id or decision.target_id
        touched = any(
            start < m.end() and m.start() < end
            for m in _plain_links(texts_before.get(field) or '')
            if int(m.group('id')) == linked and m.group('label') == words
            for start, end, _ in changes.get(field, ())
        )
        if not touched:
            decision.restore = {**restore, 'after': locale.version}


def _put_back(decision, locale, near=None):
    """Put the suggestion of a decision undone back, as it is in the text now.

    At its place if the text is the one it was made on; else at the same words
    (add: outside a link; retarget: the link to the document linked then) the
    nearest to `near`, its other mentions left to the next run. Return the
    suggestion, or None: not in the text any more, or suggested again
    meanwhile, or its name set aside since, or its document merged since
    (the next run decides).
    """
    level = _level_now(decision)
    if level is None:
        return None
    if decision.target_id is not None:
        # merged since: apply as suggested would link the retired id (a
        # duplicate removed may be of any type: an article, an image...)
        target = DBSession.get(Document, decision.target_id)
        if (
            target is None
            or target.redirects_to
            or (decision.action != 'remove' and target.type not in TARGET_TYPES)
        ):
            return None
    restore = decision.restore
    field = restore['field']
    text = getattr(locale, field, None) if field in ALL_TEXT_FIELDS else None
    if text is None:
        return None
    s = LinkSuggestion
    if DBSession.execute(
        select(s.id).where(
            s.document_id == decision.document_id,
            s.lang == decision.lang,
            s.action == decision.action,
            s.target_id == decision.target_id,
        )
    ).first():
        return None
    if decision.action == 'add' and any(
        decision.target_id in linked_targets(getattr(locale, f, None) or '')
        for f in ALL_TEXT_FIELDS
    ):
        return None  # linked meanwhile
    mentions = []
    if (
        near is None
        and restore['locale_version'] == locale.version
        and restore.get('locale') == locale.id
    ):
        place, mentions = (restore['start'], restore['end']), restore['mentions']
        if decision.action == 'add':
            # dismissed under former rules, maybe: not in a quote...
            plain = {
                f: _in_plain_text(getattr(locale, f, None) or '')
                for f in {field, *(m[0] for m in mentions)}
            }
            mentions = [m for m in mentions if plain[m[0]](m[1], m[2])]
            if not plain[field](*place):
                place = _words_at(text, decision.matched, place[0])
                # else the same words in another field
                same = [
                    m
                    for m in mentions
                    if getattr(locale, m[0])[m[1] : m[2]] == decision.matched
                ]
                if place is None and same:
                    field, *place = same[0]
                if place is not None:
                    mentions = [m for m in mentions if m != [field, *place]]
    elif decision.action == 'add':
        place = _words_at(
            text, decision.matched, restore['start'] if near is None else near
        )
    elif decision.action == 'retarget':
        at = restore['start'] if near is None else near
        found = [
            (abs(m.start() - at), m.start(), m.end())
            for m in _plain_links(text)
            if int(m.group('id')) == decision.current_target_id
            and m.group('label') == decision.matched
        ]
        place = min(found)[1:] if found else None
    else:
        place = None  # links removed: their places are for the next run
    if place is None:
        return None
    suggestion = LinkSuggestion(
        document_id=decision.document_id,
        lang=decision.lang,
        locale_version=locale.version,
        action=decision.action,
        field=field,
        start_pos=place[0],
        end_pos=place[1],
        matched=decision.matched,
        key=decision.key,
        target_id=decision.target_id,
        current_target_id=decision.current_target_id,
        rule=decision.rule,
        level=level,
        associated=restore['associated'],
        distance_km=restore['distance_km'],
        capitalized=restore['capitalized'],
        mentions=mentions,
    )
    DBSession.add(suggestion)
    return suggestion


@write(
    validators=[body_validator(UndoSchema), _validate_undo],
    permission='moderator',
    json=True,
)
def undo_link_suggestion(request):
    """Undo a decision of the moderator: a dismissal, or the link of an apply.

    The decision is forgotten, and the suggestion is back. An apply is undone
    by a new version of the text, without the link written (with the link as
    it was, retargeted), refused once the text changed since.
    """
    # `POST` `/documents/link-suggestions/undo` {'decision': 1, 'version': 4}
    lock_decisions(DBSession)
    # read again under the lock: a run may have reverted it meanwhile
    decision = DBSession.get(
        LinkSuggestionDecision, request.validated['decision'], populate_existing=True
    )
    if decision is None or decision.reverted_at is not None:
        raise HTTPConflict('undone already: reload the text')
    # locked: the document (FOR NO KEY UPDATE), then the locale. A save of
    # the figures and the text updates them in that order; a save of the text
    # only locks its locale, then key-shares the document (its version), which
    # FOR NO KEY UPDATE lets through: no cycle with either. A merge (or a
    # change to personal) waits for the undo, or is seen.
    document = DBSession.get(
        Document,
        decision.document_id,
        with_for_update={'key_share': True},
        populate_existing=True,
    )
    DBSession.execute(
        select(DocumentLocale.id)
        .where(
            DocumentLocale.document_id == decision.document_id,
            DocumentLocale.lang == decision.lang,
        )
        .with_for_update()
    )
    # merged or personal since: not to be written any more, as apply refuses it
    if (
        document is None
        or document.redirects_to
        or not DBSession.execute(
            select(Document.document_id).where(
                Document.document_id == document.document_id, collaborative(Document)
            )
        ).first()
    ):
        raise HTTPConflict('the document is merged or not collaborative any more')
    lang = decision.lang
    locale = document.get_locale(lang)
    if locale is None:
        raise HTTPConflict('the text is gone')
    versions = text_comment = None
    if decision.outcome == DISMISSED:
        DBSession.delete(decision)
        DBSession.flush()
        restored = _put_back(decision, locale)
    else:
        if locale.version != request.validated['version']:
            raise HTTPConflict('the text changed: undo it from the history')
        if (
            decision.restore.get('after') != locale.version
            or decision.restore.get('locale') != locale.id
        ):
            # edited since the apply (not by an apply or an undo): the link
            # found may be a contributor's, at the same words
            raise HTTPConflict('the text changed: undo it from the history')
        field, words, *replaced = decision.restore['link']
        linked = decision.corrected_target_id or decision.target_id
        text = getattr(locale, field, None) if field in ALL_TEXT_FIELDS else None
        # not a link in code: a contributor may have quoted it there
        links = [
            m
            for m in _plain_links(text or '')
            if int(m.group('id')) == linked and m.group('label') == words
        ]
        if len(links) != 1:
            raise HTTPConflict('the link changed: undo it from the history')
        link = links[0]
        new = words
        if decision.action == 'retarget':
            linked_before = DBSession.get(Document, decision.current_target_id)
            if (
                linked_before is None
                or linked_before.redirects_to
                or linked_before.type not in LINK_PATHS
            ):
                raise HTTPConflict('the document linked before is gone')
            # the link as it was (its language, its section), else rebuilt
            new = (
                replaced[0]
                if replaced
                else _link(linked_before.type, linked_before.document_id, words)
            )
        before = locale.version
        changes = {field: [(link.start(), link.end(), new)]}
        texts_before, versions, text_comment, update_types = _write_text(
            request, document, locale, changes, {UNDO: 1}
        )
        others = _others(document.document_id, lang)
        if decision.action == 'retarget':
            # linked again: an ADD of it is done (one of an older version too:
            # the next run would take it for a link written by a contributor),
            # a retarget to it stale, as after an apply
            for suggestion in list(others):
                if (
                    suggestion.target_id == decision.current_target_id
                    and suggestion.action == 'add'
                ):
                    others.remove(suggestion)
                    DBSession.delete(suggestion)
            others = [s for s in others if s.target_id != decision.current_target_id]
        _follow(others, _shifts(changes), before, locale.version)
        DBSession.delete(decision)
        DBSession.flush()
        _carry(locale, before, changes, texts_before)
        DBSession.flush()
        restored = _put_back(
            decision,
            locale,
            near=link.start() if field == decision.restore['field'] else None,
        )
        _published(request, document, update_types)
    DBSession.flush()
    return {
        'document_id': document.document_id,
        'lang': lang,
        'version': locale.version,
        'versions': versions,
        'comment': text_comment,
        'restored': restored.id if restored is not None else None,
        'suggestions': _answer(
            document.document_id, lang, _others(document.document_id, lang)
        ),
    }


def _last_version(document_id, lang):
    """Return the id of the last version of a locale."""
    return DBSession.execute(
        select(func.max(DocumentVersion.id)).where(
            DocumentVersion.document_id == document_id, DocumentVersion.lang == lang
        )
    ).scalar()


def link_suggestion_stats(days=STATS_DAYS, now=None):
    """Return the measures of the rules, the names most dismissed, the runs."""
    now = now or datetime.now(UTC)
    since = now - timedelta(days=days)
    s, d = LinkSuggestion, LinkSuggestionDecision
    rules = {}

    def rule(name):
        return rules.setdefault(
            name,
            {
                'rule': name,
                'open': {level: 0 for level in LEVELS},
                'decisions': {
                    outcome: 0
                    for outcome in (
                        APPLIED,
                        CORRECTED,
                        DISMISSED,
                        LINKED_BY_CONTRIBUTOR,
                        AUTOMATIC,
                    )
                },
                'reverted': 0,
                'moderators': 0,
            },
        )

    for name, level, count in DBSession.execute(
        select(s.rule, s.level, func.count()).group_by(s.rule, s.level)
    ):
        rule(name)['open'][level] = count
    recent = d.decided_at >= since
    for name, outcome, count in DBSession.execute(
        select(d.rule, d.outcome, func.count())
        .where(recent)
        .group_by(d.rule, d.outcome)
    ):
        rule(name)['decisions'][outcome] = count
    for name, reverted, moderators in DBSession.execute(
        select(
            d.rule,
            func.count().filter(d.reverted_at.is_not(None)),
            func.count(d.user_id.distinct()),
        )
        .where(recent)
        .group_by(d.rule)
    ):
        rule(name)['reverted'] = reverted
        rule(name)['moderators'] = moderators
    for measures in rules.values():
        decisions = measures['decisions']
        by_moderators = decisions[APPLIED] + decisions[CORRECTED] + decisions[DISMISSED]
        measures['automatic_ready'] = (
            by_moderators >= AUTOMATIC_MIN_DECISIONS
            and measures['moderators'] >= AUTOMATIC_MIN_MODERATORS
            and decisions[DISMISSED] == 0
            and decisions[CORRECTED] == 0
            and measures['reverted'] == 0
        )

    dismissed = func.count().filter(d.outcome == DISMISSED)
    overrides = dict(
        DBSession.execute(
            select(LinkSuggestionKeyOverride.key, LinkSuggestionKeyOverride.action)
        ).all()
    )
    names = []
    for key, total, n_dismissed in DBSession.execute(
        select(d.key, func.count(), dismissed)
        .where(d.action == 'add')
        .group_by(d.key)
        .having(dismissed > 0)
        .order_by(dismissed.desc(), d.key)
        .limit(NAMES_MAX)
    ):
        share = n_dismissed / total
        level = None
        if total >= BLOCK_MIN_DECISIONS and share >= BLOCK_DISMISSED:
            level = BLOCK
        elif total >= CHECK_MIN_DECISIONS and share > CHECK_DISMISSED:
            level = CHECK
        names.append(
            {
                'key': key,
                'decisions': total,
                'dismissed': n_dismissed,
                'level': level,
                'override': overrides.get(key),
            }
        )

    r = LinkSuggestionRun
    runs = [
        {
            'kind': run.kind,
            'started_at': run.started_at,
            'duration': run.duration,
            'cpu': run.cpu,
            'locales': run.locales,
            'added': run.added,
            'removed': run.removed,
            'error': run.error,
        }
        for run in DBSession.execute(
            select(r).order_by(r.started_at.desc()).limit(RUNS_MAX)
        ).scalars()
    ]
    return {
        'days': days,
        'rules': sorted(rules.values(), key=lambda m: m['rule']),
        'names': names,
        'runs': runs,
    }


def read_link_suggestion_stats(request):
    """Return the measures of the suggestions of internal links (moderation)."""
    # GET /documents/link-suggestions/stats?days=90
    return link_suggestion_stats(request.validated.get('days') or STATS_DAYS)


# The suggestions of a text being edited, for every contributor (the editor,
# docs/link-suggestions.md, step 3): the links to add only, without rule nor
# level, nothing stored.

# the text of a call at most (all its fields), in characters
MATCH_MAX_CHARS = 200_000
# the associations of a call at most
MATCH_MAX_ASSOCIATIONS = 500
# the extent of EPSG:3857, in metres
MATCH_MAX_COORDINATE = 20_037_508.34
_MATCH_FIELDS = {f for fields in TEXT_FIELDS.values() for f in fields}


class MatchSchema(Schema):
    # null: a document being created
    document_id: Int = None
    document_type: OneOf(list(SOURCE_TYPES))
    # an article: only the collaborative ones are analysed
    article_type: Str(max_length=20) = None
    lang: OneOf(default_langs)
    # {field: text}: the texts of the locale being edited, as they are
    fields: dict[str, str | None]
    # all the documents associated in the editor, saved or not: those saved
    # are not read (null or [] for none)
    associations: Seq(Int) = None
    # the point of the document in the editor (EPSG:3857), new or moved
    point: Seq(FiniteFloat) = None


def _validate_match(request, **kwargs):
    validated = request.validated
    fields = validated.get('fields') or {}
    unknown = set(fields) - _MATCH_FIELDS
    if unknown:
        request.errors.add('body', 'fields', f'unknown fields: {sorted(unknown)}')
    if sum(len(text or '') for text in fields.values()) > MATCH_MAX_CHARS:
        request.errors.add(
            'body', 'fields', f'longer than {MATCH_MAX_CHARS} characters'
        )
    if len(validated.get('associations') or ()) > MATCH_MAX_ASSOCIATIONS:
        request.errors.add('body', 'associations', 'too many associations')
    point = validated.get('point')
    if point is not None and (
        len(point) != 2
        or None in point
        or any(abs(c) > MATCH_MAX_COORDINATE for c in point)
    ):
        request.errors.add('body', 'point', 'two coordinates (EPSG:3857)')


def _match_source(validated):
    """Return (id, type, point) of the document analysed, or None if not analysed.

    Its id is 0 when it is being created. For a saved document, its type and
    whether it is analysed (a collaborative article) are the database's: an
    article saved as personal is not analysed until saved as collaborative.
    The point sent wins (the editor's), and an article type sent other than
    collaborative is not analysed.
    """
    document_id = validated.get('document_id')
    doc_type = validated['document_type']
    point = validated.get('point')
    if validated.get('article_type') not in (None, 'collab'):
        return None
    if document_id is None:
        if doc_type == 'c' and validated.get('article_type') is None:
            return None
        return 0, doc_type, tuple(point) if point else None
    saved = load.read_documents(DBSession, {document_id}).get(document_id)
    if saved is None:
        # not a collaborative document analysed, deleted or merged
        return None
    saved_type, saved_point = saved
    return document_id, saved_type, tuple(point) if point else saved_point


def match_link_suggestions(validated):
    """Return the links to add in a text being edited (see MatchSchema)."""
    source = _match_source(validated)
    if source is None:
        return {'analysed': False, 'suggestions': []}
    document_id, doc_type, point = source
    lang = validated['lang']
    fields = {f: t for f, t in validated['fields'].items() if t}
    index = load.call_index(
        DBSession, document_id, doc_type, point, validated.get('associations') or []
    )
    # the names written, found once: their capitalization rates
    keys = set()
    for written in fields.values():
        masked = mask(written)
        found = index.spans.setdefault(masked, list(matching.spans(index, masked)))
        keys |= {span[2] for span in found}
    feedback = read_feedback(DBSession, document_id, lang, with_levels=False)
    *_, rows, _, _ = _analysed(
        index,
        read_cap_rates(DBSession, keys),
        feedback,
        document_id,
        doc_type,
        lang,
        None,
        fields,
    )
    # the links to add, without the pairs dismissed, corrected or reverted (kept
    # in the rows for the job, which reads the decisions again)
    rows = [
        r
        for r in rows
        if r['action'] == ADD
        and (document_id, lang, ADD, r['target_id']) not in feedback.excluded
    ]
    # the names the moderators set aside, or the decisions (the levels are not
    # shown to the contributors: a name to check is suggested as the others)
    levels = name_levels(DBSession, {r['key'] for r in rows})
    rows = [r for r in rows if levels.get(r['key'][:250]) != BLOCK]
    # in the order of the fields and of the text (the generic words come last)
    rows.sort(key=lambda r: (_FIELD_ORDER.index(r['field']), r['start_pos']))
    targets = {r['target_id'] for r in rows}
    types, _, areas, waypoint_types = _titles(targets)
    elevations = (
        dict(
            DBSession.execute(
                select(Waypoint.document_id, Waypoint.elevation).where(
                    Waypoint.document_id.in_(list(targets))
                )
            ).all()
        )
        if targets
        else {}
    )
    fallback = document_locales(targets)

    def target(target_id):
        indexed = index.targets.get(target_id)
        title = indexed.title(lang) if indexed else None
        default_title, default_prefix = fallback.get(target_id, (None, None))
        prefix = indexed.prefixes.get(lang) if indexed and title else default_prefix
        return {
            'document_id': target_id,
            'document_type': types.get(target_id),
            'waypoint_type': waypoint_types.get(target_id),
            # in the language of the text, else in the first of the default ones
            'title': title or default_title,
            'title_prefix': prefix or None,
            'elevation': elevations.get(target_id),
            'areas': areas.get(target_id, []),
        }

    return {
        'analysed': True,
        'suggestions': [
            {
                'field': r['field'],
                'start': r['start_pos'],
                'end': r['end_pos'],
                # the words written (stored rows cut them at 250 characters)
                'matched': fields[r['field']][r['start_pos'] : r['end_pos']],
                'mentions': r['mentions'],
                'target': target(r['target_id']),
            }
            for r in rows
        ],
    }


@write(
    validators=[body_validator(MatchSchema), _validate_match],
    permission='authenticated',
    json=True,
)
def match_link_suggestions_view(request):
    """Return the links to add in a text being edited: nothing is stored."""
    # `POST` `/documents/link-suggestions/match`
    return match_link_suggestions(request.validated)


dismiss_link_suggestion.response_schema = LinkSuggestionDismissed
apply_link_suggestions.response_schema = LinkSuggestionsApplied
undo_link_suggestion.response_schema = LinkSuggestionUndone
set_link_suggestion_name.response_schema = LinkSuggestionName
match_link_suggestions_view.response_schema = LinkSuggestionsMatched
