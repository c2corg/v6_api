"""The suggestions of internal links, for the moderators (c2corg_api.linksuggest).

The job keeps guidebook.link_suggestions: in the texts of the collaborative
documents, the names of waypoints and routes without a link (add), the
documents linked twice (remove), the links probably meant for another
document (retarget). The moderators list them by text, see those of a
document with its texts (to apply them in the editor), dismiss them, set how
a name is suggested, and read the measures of the rules. See
docs/link-suggestions.md.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, tuple_

from c2corg_api.linksuggest import load
from c2corg_api.linksuggest.analyse import BLOCK, CHECK, HIGH
from c2corg_api.linksuggest.runs import (
    ALLOW,
    BLOCK_DISMISSED,
    BLOCK_MIN_DECISIONS,
    CHECK_DISMISSED,
    CHECK_MIN_DECISIONS,
)
from c2corg_api.models import DBSession
from c2corg_api.models.document import Document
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
from c2corg_api.schemas.base import Schema, body_validator
from c2corg_api.schemas.types import Int, OneOf, Str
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


def _conditions(validated):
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
    document_type, locales = titles
    return {
        'document_id': document_id,
        'document_type': document_type.get(document_id),
        **title_fields(locales, document_id),
    }


def _titles(ids):
    ids = {i for i in ids if i}
    types = dict(
        DBSession.execute(
            select(Document.document_id, Document.type).where(
                Document.document_id.in_(list(ids))
            )
        ).all()
    )
    return types, document_locales(ids)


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
    # &offset=&limit=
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
    suggestion = DBSession.get(LinkSuggestion, request.validated['id'])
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
    elif action == CHECK:
        DBSession.execute(
            LinkSuggestion.__table__.update()
            .where(LinkSuggestion.key == key, LinkSuggestion.action == 'add')
            .values(level=CHECK)
        )
    DBSession.flush()
    return {'key': key, 'action': action}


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


dismiss_link_suggestion.response_schema = LinkSuggestionDismissed
set_link_suggestion_name.response_schema = LinkSuggestionName
