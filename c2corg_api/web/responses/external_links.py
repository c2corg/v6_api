"""The answers of the external links routes (views.external_links)."""

import datetime
from typing import Literal

from pydantic import ConfigDict, Field

from c2corg_api.web.responses import Inline, JsonObject, ResponseModel
from c2corg_api.web.responses.moderation import TitledDocument, UserSummary


class LinkArchive(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The archived copy proposed for a link whose page is gone (Wayback '
                'Machine), and the decision of a moderator; null: never looked up.'
            ),
            'type': ['object', 'null'],
        }
    )

    url: str | None = Field(
        None,
        description='https://web.archive.org/web/<14 digits>/<address>; null: '
        'no copy found.',
    )
    captured_at: datetime.datetime | None = None
    title: str | None = None
    doubts: list[Literal['file', 'soft_404', 'parked', 'title_changed', 'home']] = (
        Field(None, description='What to look at before using it.')
    )
    looked_up_at: datetime.datetime | None = None
    review: Literal['validated', 'refused'] | None = None
    reviewed_at: datetime.datetime | None = None
    reviewed_by: UserSummary | None = None
    copy_status: Literal['unchecked', 'ok', 'failing', 'dead'] | None = Field(
        None,
        description='The check of the copy the texts link (review validated): '
        'whether the archive still shows it, checked again every 5 years once '
        'fine; dead: it does not any more, to fix by hand. Null: not checked '
        'yet, or no copy used.',
    )
    copy_checked_at: datetime.datetime | None = None


class ArchiveDecision(ResponseModel):
    url: str
    archive: LinkArchive
    documents: list[int] = Field(
        description='The documents changed (a new version each).'
    )
    skipped: list[JsonObject] = Field(
        description='The texts (document_id, lang) or fields (document_id, '
        'field) where the address is written otherwise: to change by hand.'
    )


class SkippedPlace(Inline):
    """A text or field of a document left as it was: to change by hand."""

    document_id: int
    lang: str = Field(None, description='A text, in this language.')
    field: str = Field(None, description='A field holding the address (`url`).')


class LinkCounts(Inline):
    """The links of the search (host, q, reviewed), by status."""

    gone: int
    dead: int
    failing: int
    parked: int
    suspect: int
    offsite: int
    moved: int
    blocked: int
    ok: int
    unchecked: int


class ExternalLinkDocument(TitledDocument):
    """A collaborative document linking an address."""

    langs: list[str] = Field(description='The languages of its texts linking it.')
    fields: list[str] = Field(description='Its fields holding it (`url`...).')
    labels: list[str] = Field(description='The labels of the link in its texts.')
    other_site_labels: list[str] = Field(
        description='Its labels that are the address of another site than the '
        'link: a link half updated, or deceptive.'
    )
    bare: bool = Field(description='A text writes the address alone.')
    added_at: datetime.datetime | None = Field(
        description='When the link was last added to it; null: before it was recorded.'
    )
    added_by: UserSummary | None


class LinkVideo(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The video of a link to YouTube, Vimeo or Dailymotion, as its site '
                'says (oEmbed, asked by the video checker); null: not a video.'
            ),
            'type': ['object', 'null'],
        }
    )

    provider: Literal['youtube', 'vimeo', 'dailymotion']
    video_id: str
    status: Literal['ok', 'gone', 'restricted', 'unchecked'] = Field(
        description='`ok`: it plays; `gone`: removed; `restricted`: private, or '
        'not playable on other sites; `unchecked`: not asked yet.'
    )
    title: str | None = Field(description='`ok` only.')
    author_name: str | None = Field(description='`ok` only.')
    checked_at: datetime.datetime | None


class ExternalLink(ResponseModel):
    """A link to another site, as last checked, and its review."""

    url: str
    host: str
    host_review: Literal['trusted'] | None
    status: str = Field(
        description='unchecked, ok, moved, offsite, parked, suspect, failing, '
        'dead or blocked.'
    )
    http_status: int | None
    error: str | None = Field(description='The kind of error: dns, tls, home...')
    final_url: str | None = Field(description='Where the redirections led.')
    permanent: bool | None = Field(
        description='Led there by permanent redirections only; null: not known.'
    )
    replaceable: bool = Field(
        description='It may be replaced by final_url in the texts '
        '(`POST /documents/external-links/replace`).'
    )
    first_title: str | None
    last_title: str | None
    failures: int
    first_failure_at: datetime.datetime | None
    last_ok_at: datetime.datetime | None
    last_checked_at: datetime.datetime | None
    next_check_at: datetime.datetime | None
    review: Literal['genuine', 'gone', 'taken_over'] | None
    reviewed_at: datetime.datetime | None
    documents_count: int
    documents: list[ExternalLinkDocument] = Field(
        description='The documents linking it (the 20 first).'
    )
    reviewed_by: UserSummary | None
    archive: LinkArchive
    host_uncheckable: bool = Field(
        description='Its host is one the checker cannot read: checked by hand.'
    )
    hand_check_due: bool
    new: bool = Field(description='Added lately by a contributor, and not reviewed.')
    video: LinkVideo | None


class ExternalLinks(ResponseModel):
    """The checked links to other sites of the collaborative documents."""

    total: int
    counts: LinkCounts
    hand_checks: int = Field(description='The links to check by hand (`hand`).')
    new_links: int = Field(description='The links added lately (`new`).')
    archived_links: int = Field(
        description='The links replaced by their archived copy (`archived`).'
    )
    videos_not_playable: int = Field(
        description='The links of videos removed or not playable (`video`).'
    )
    links: list[ExternalLink]


class MarkedLink(Inline):
    url: str
    mark: Literal['broken', 'doubtful', 'hand', 'moved'] = Field(
        description='`broken`: not the page any more, `doubtful`, `hand`: to '
        'check by hand, `moved`: to replace by the address it leads to.'
    )
    status: str
    review: Literal['genuine', 'gone', 'taken_over'] | None
    error: str | None
    http_status: int | None
    final_url: str | None
    last_checked_at: datetime.datetime | None
    reviewed_at: datetime.datetime | None = Field(
        description='The last review, or hand check; null: never.'
    )
    langs: list[str] = Field(description='The languages of the texts linking it.')
    fields: list[str] = Field(description='The fields holding it.')


class DocumentExternalLinks(ResponseModel):
    """The links to other sites of a document that need a look, marked."""

    links: list[MarkedLink]


class LinkReview(ResponseModel):
    url: str
    review: Literal['genuine', 'gone', 'taken_over'] | None


class HostReview(ResponseModel):
    host: str
    review: Literal['trusted'] | None


class LinkRecheck(ResponseModel):
    url: str
    next_check_at: datetime.datetime = Field(
        description='At the next run of the checker.'
    )


class LinkReplaced(ResponseModel):
    url: str
    new_url: str = Field(description='The address written instead.')
    documents: list[int] = Field(
        description='The documents changed (a new version each).'
    )
    skipped: list[SkippedPlace] = Field(
        description='Where the address is written otherwise: to change by hand.'
    )
