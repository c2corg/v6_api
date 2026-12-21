"""The answers of the internal link suggestion routes (views.link_suggestions)."""

import datetime
from typing import Literal

from pydantic import Field

from c2corg_api.web.responses import Inline, JsonObject, ResponseModel

Level = Literal['high', 'check']
Action = Literal['add', 'remove', 'retarget']
NameAction = Literal['block', 'check', 'allow']


class SuggestedArea(Inline):
    """An area a document is in."""

    document_id: int
    area_type: str | None = Field(description='range, admin_limits or country.')
    title: str | None


class SuggestedDocument(Inline):
    """A document of a suggestion, with its title and its areas."""

    document_id: int
    document_type: str | None = Field(description='The document type, e.g. `w`.')
    title: str | None = Field(
        description='The title, in the first of the default languages it has.'
    )
    title_prefix: str | None = Field(
        description='The title of the main waypoint of a route, null for the '
        'other types.'
    )
    waypoint_type: str | None = Field(
        None,
        description='The type of a waypoint (hut, summit...), null for the '
        'other types.',
    )
    areas: list[SuggestedArea] = Field(
        default_factory=list,
        description='Its areas: ranges first, then administrative limits and '
        'countries.',
    )


class Suggestion(Inline):
    """A link to add, remove or retarget in a text."""

    id: int
    action: Action = Field(
        description='add: a name without a link; remove: a document linked '
        'again (the link after the one kept); retarget: a link whose words name '
        'another document.'
    )
    field: str = Field(description='The field of the locale, e.g. `description`.')
    start: int = Field(description='The offset of the name, or of the link.')
    end: int
    matched: str = Field(description='The words, as written.')
    key: str = Field(description='The name, folded: what the feedback is about.')
    rule: str = Field(description='The group whose quality is measured.')
    level: Level = Field(description='high: reliable; check: to look at.')
    associated: bool = Field(description='The target is associated with it.')
    distance_km: float | None = None
    capitalized: bool
    mentions: list[list[str | int]] = Field(
        description='add: the other mentions of the name, where the link may '
        'go; remove: all the links to remove. [field, start, end]'
    )
    target: SuggestedDocument = Field(
        description='The document to link (add, retarget), or linked twice.'
    )
    current_target: SuggestedDocument | None = Field(
        description='retarget: the document linked now.'
    )
    stale: bool = Field(
        description='The text changed since the analysis: the positions may be '
        'wrong until the next run.'
    )
    excerpt: str | None = Field(None, description='The text around (the list).')


class SuggestedLocale(Inline):
    """The suggestions of a text (a locale)."""

    document: SuggestedDocument
    lang: str
    version: int | None = Field(description='The version of the locale now.')
    suggestions: list[Suggestion]


class RangeCount(Inline):
    """A range and its texts with suggestions."""

    document_id: int
    title: str | None
    texts: int


class LinkSuggestions(ResponseModel):
    total: int = Field(description='The texts with suggestions (the filters).')
    ranges: list[RangeCount] | None = Field(
        None,
        description='On the first page: the ranges of these texts (the '
        'filters but the area), the most first, for the area filter.',
    )
    counts: dict[Level, int] = Field(description='The suggestions, by level.')
    locales: list[SuggestedLocale] = Field(
        description='The texts with the most suggestions first.'
    )


class DocumentLocaleSuggestions(Inline):
    """The texts of a locale and their suggestions, to edit them inline."""

    lang: str
    version: int | None
    fields: JsonObject = Field(description='{field: text}, in the page order.')
    suggestions: list[Suggestion]


class DocumentLinkSuggestions(ResponseModel):
    document: SuggestedDocument
    locales: list[DocumentLocaleSuggestions]


class VersionRange(Inline):
    """The versions to compare (the diff of the UI)."""

    from_: int | None = Field(alias='from', description='The version before.')
    to: int | None = Field(description='The version written.')


class AppliedDecision(Inline):
    """The decision recording a suggestion applied."""

    suggestion: int
    decision: int


class LinkSuggestionsApplied(ResponseModel):
    document_id: int
    lang: str
    version: int = Field(description='The version of the locale now.')
    versions: VersionRange
    comment: str = Field(description='The comment of the version written.')
    applied: int = Field(description='As suggested.')
    corrected: int = Field(description='Another document, other words or place.')
    decisions: list[AppliedDecision] = Field(
        description='The decision of each suggestion applied, to undo it.'
    )
    suggestions: list[Suggestion] = Field(
        description='The suggestions left in this text, at their new positions.'
    )


class LinkSuggestionDismissed(ResponseModel):
    id: int
    outcome: Literal['dismissed']
    decision: int | None = Field(
        description='The decision, to undo it; null: the pair was dismissed before.'
    )


class LinkSuggestionUndone(ResponseModel):
    document_id: int
    lang: str
    version: int = Field(description='The version of the locale now.')
    versions: VersionRange | None = Field(
        description='An apply undone: the version written; null: a dismissal.'
    )
    comment: str | None = Field(description='The comment of the version written.')
    restored: int | None = Field(
        description='The suggestion back; null: not in the text any more (the '
        'next run decides).'
    )
    suggestions: list[Suggestion] = Field(
        description='The suggestions of this text, at their new positions.'
    )


class LinkSuggestionName(ResponseModel):
    key: str
    action: NameAction | None = Field(
        description='How the name is suggested: set aside, to check, allowed; '
        'null: as the decisions say.'
    )


class RuleMeasures(Inline):
    """The measures of a rule: its open suggestions and the decisions."""

    rule: str
    open: dict[Level, int]
    decisions: dict[str, int] = Field(
        description='By outcome: applied, corrected, dismissed, '
        'linked_by_contributor, automatic.'
    )
    reverted: int = Field(description='Applied, then the link removed.')
    moderators: int = Field(description='The moderators who decided.')
    automatic_ready: bool = Field(
        description='Enough decisions by enough moderators, none dismissed, '
        'corrected nor reverted: may be applied automatically.'
    )


class NameMeasures(Inline):
    """A name dismissed, and how it is suggested."""

    key: str
    decisions: int
    dismissed: int
    level: Literal['block', 'check'] | None = Field(
        description='As the decisions say: set aside, or to check.'
    )
    override: NameAction | None = Field(description="A moderator's choice.")


class RunMeasures(Inline):
    """A run of the job."""

    kind: Literal['full', 'incremental']
    started_at: datetime.datetime
    duration: float | None = Field(description='Seconds.')
    cpu: float | None = Field(description='Seconds of CPU.')
    locales: int | None
    added: int | None = Field(description='The suggestions written.')
    removed: int | None = Field(description='The suggestions replaced.')
    error: str | None


class LinkSuggestionStats(ResponseModel):
    days: int = Field(description='The period of the decisions measured.')
    rules: list[RuleMeasures]
    names: list[NameMeasures] = Field(description='The most dismissed first.')
    runs: list[RunMeasures] = Field(description='The last ones first.')


class MatchedDocument(Inline):
    """The document of a link to add in a text being edited."""

    document_id: int
    document_type: str | None = Field(description='The document type, e.g. `w`.')
    waypoint_type: str | None = Field(
        description='The type of a waypoint (hut, summit...), null for the other types.'
    )
    title: str | None = Field(
        description='The title, in the language of the text, else in the first '
        'of the default languages it has.'
    )
    title_prefix: str | None = Field(
        description='The title of the main waypoint of a route, null for the '
        'other types.'
    )
    elevation: int | None = Field(description='The elevation of a waypoint.')
    areas: list[SuggestedArea] = Field(
        description='Its areas: ranges first, then administrative limits and countries.'
    )


class MatchedSuggestion(Inline):
    """A name without a link in a text being edited."""

    field: str = Field(description='The field of the locale, e.g. `description`.')
    start: int = Field(description='The offset of the name, in characters.')
    end: int
    matched: str = Field(description='The words, as written.')
    mentions: list[list[str | int]] = Field(
        description='The other mentions of the name, where the link may go '
        'instead (one link per document). [field, start, end]'
    )
    target: MatchedDocument = Field(description='The document to link.')


class LinkSuggestionsMatched(ResponseModel):
    analysed: bool = Field(
        description='false: a document the suggestions skip (an article not '
        'collaborative, a document deleted or merged), without suggestions. '
        'The types never analysed (an outing...) are refused (422).'
    )
    suggestions: list[MatchedSuggestion] = Field(
        description='The links to add, in the order of the fields and of the text.'
    )
