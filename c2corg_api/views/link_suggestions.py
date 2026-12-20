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
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, tuple_
from sqlalchemy.orm.exc import StaleDataError

from c2corg_api.httpexceptions import HTTPConflict
from c2corg_api.linksuggest import load, matching
from c2corg_api.linksuggest.analyse import ADD, BLOCK, CHECK, HIGH
from c2corg_api.linksuggest.comments import comment
from c2corg_api.linksuggest.names import (
    SOURCE_TYPES,
    TARGET_TYPES,
    TEXT_FIELDS,
    WIKILINK_RE,
    mask,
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
from c2corg_api.models.document import Document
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
    rows = DBSession.execute(
        select(Area.document_id, func.count())
        .select_from(texts)
        .join(AreaAssociation, AreaAssociation.document_id == texts.c.document_id)
        .join(Area, Area.document_id == AreaAssociation.area_id)
        .where(Area.area_type == 'range')
        .group_by(Area.document_id)
        .order_by(func.count().desc(), Area.document_id)
        .limit(RANGES_MAX)
    ).all()
    titles = document_locales({area_id for area_id, _ in rows})
    return [
        {
            'document_id': area_id,
            'title': titles.get(area_id, (None, None))[0],
            'texts': count,
        }
        for area_id, count in rows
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
    )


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
        DBSession.add(
            decision_of(
                suggestion,
                DISMISSED,
                request.authenticated_userid,
                reason=request.validated.get('reason'),
                text=fields.get(suggestion.field),
            )
        )
    DBSession.delete(suggestion)
    DBSession.flush()
    return {'id': request.validated['id'], 'outcome': DISMISSED}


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
    for suggestion in suggestions:
        edits, outcomes[suggestion.id] = _change(
            suggestion, items[suggestion.id], locale, targets
        )
        for field, start, end, new in edits:
            changes.setdefault(field, []).append((start, end, new))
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

    # the links written or removed, by action
    counts = {}
    for suggestion in suggestions:
        n = len(suggestion.mentions or [0]) if suggestion.action == 'remove' else 1
        counts[suggestion.action] = counts.get(suggestion.action, 0) + n
    user_id = request.authenticated_userid
    try:
        DBSession.flush()
    except StaleDataError as e:
        # a contributor saved the text since it was read
        raise HTTPConflict('the text changed: reload it') from e
    update_types, changed_langs = document.get_update_type(old_versions)
    version_from = _last_version(document.document_id, lang)
    text_comment = comment(lang, counts)
    update_version(document, user_id, text_comment, update_types, changed_langs)
    DBSession.flush()
    version_to = _last_version(document.document_id, lang)

    applied = corrected = 0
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
        decision.version_id = version_to
        if outcome == CORRECTED:
            corrected += 1
            # the target as suggested stays: the one linked instead apart
            target_id = items[suggestion.id].get('target_id')
            if target_id is not None and target_id != suggestion.target_id:
                decision.corrected_target_id = target_id
        else:
            applied += 1
        DBSession.add(decision)
        DBSession.delete(suggestion)

    # the rest of the text stays usable: its positions follow the new text
    done = set(items)
    edits = {
        field: [(start, end, len(new) - (end - start)) for start, end, new in fc]
        for field, fc in changes.items()
    }
    remaining = (
        DBSession.execute(
            select(LinkSuggestion).where(
                LinkSuggestion.document_id == document.document_id,
                LinkSuggestion.lang == lang,
                LinkSuggestion.id.not_in(done),
            )
        )
        .scalars()
        .all()
    )
    # the documents linked by this apply: an ADD to one of them is done, a
    # retarget to one would link it twice (stale until the next run)
    linked_now = {
        items[s.id].get('target_id') or s.target_id
        for s in suggestions
        if s.action != 'remove'
    }
    for suggestion in list(remaining):
        if suggestion.locale_version != validated['version']:
            continue
        if suggestion.target_id in linked_now:
            if suggestion.action == 'add':
                remaining.remove(suggestion)
                DBSession.delete(suggestion)
            continue
        field_edits = edits.get(suggestion.field, [])
        if any(
            a < suggestion.end_pos and suggestion.start_pos < b
            for a, b, _ in field_edits
        ):
            continue  # its words changed: stale until the next run

        def touched(f, a, b):
            return any(c < b and a < e for c, e, _ in edits.get(f, []))

        if suggestion.action == 'remove' and any(
            touched(*m) for m in suggestion.mentions
        ):
            continue  # one of the links to remove changed: stale
        shift = sum(d for _, b, d in field_edits if b <= suggestion.start_pos)
        suggestion.start_pos += shift
        suggestion.end_pos += shift
        # the other mentions of a name, but those now in a link written
        suggestion.mentions = [
            [
                f,
                a + sum(d for _, e, d in edits.get(f, []) if e <= a),
                b + sum(d for _, e, d in edits.get(f, []) if e <= a),
            ]
            for f, a, b in suggestion.mentions
            if not touched(f, a, b)
        ]
        suggestion.locale_version = locale.version
    update_feed_document_update(document, user_id, update_types)
    update_cache_version(document)
    DBSession.flush()
    notify_es_syncer(request.registry.queue_config)

    texts = _texts({(document.document_id, lang)})
    titles = _titles(
        {document.document_id}
        | {r.target_id for r in remaining}
        | {r.current_target_id for r in remaining}
    )
    return {
        'document_id': document.document_id,
        'lang': lang,
        'version': locale.version,
        'versions': {'from': version_from, 'to': version_to},
        'comment': text_comment,
        'applied': applied,
        'corrected': corrected,
        'suggestions': [_suggestion(r, texts, titles) for r in remaining],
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
    rows = [r for r in rows if r['action'] == ADD]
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
set_link_suggestion_name.response_schema = LinkSuggestionName
match_link_suggestions_view.response_schema = LinkSuggestionsMatched
