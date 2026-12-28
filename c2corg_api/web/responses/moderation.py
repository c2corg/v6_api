"""The answers of the moderation routes (web.document_actions).

As the views build them: views.document_trash and views.document_unmerge (the
deleted and merged documents), views.document_delete (the images of a
deletion), views.image_orphans, views.image_embeds, views.image_duplicates,
views.image_rotate, views.document_links (the broken links) and
views.site_addresses.
"""

import datetime
from typing import Annotated, Literal

from pydantic import Field

from c2corg_api.web.responses import Inline, JsonObject, ResponseModel


class UserSummary(Inline):
    """A user, as the moderation lists show one."""

    user_id: int
    # null: a user removed since
    name: str | None = Field(description='The name; null: a user removed since.')
    forum_username: str | None
    moderator: bool = Field(description='The user is a moderator.')


class TitledDocument(Inline):
    document_id: int
    document_type: str = Field(description='The document type, e.g. `r`.')
    title: str | None = Field(
        description='The title, in the first of the default languages it has.'
    )
    title_prefix: str | None = Field(
        description='The title of the main waypoint of a route, null for the '
        'other types.'
    )


class LinkingDocument(TitledDocument):
    """A document whose texts show or link another one."""

    langs: list[str] = Field(description='The languages of its texts doing it.')


class Deletion(Inline):
    """The deletion that can bring a document back (a restore)."""

    entry_id: int = Field(
        description='The deleted document to restore '
        '(`POST /documents/deleted/{id}/restore`).'
    )
    document_id: int = Field(
        description='The document deleted: the one asked, or the one it was '
        'deleted with.'
    )
    document_type: str
    deleted_at: datetime.datetime
    expires_at: datetime.datetime = Field(
        description='When the deletion can no longer be undone.'
    )
    by: UserSummary | None = Field(description='Who deleted it.')


# the deleted and merged documents


class DeletedLocale(Inline):
    lang: str
    title: str


class DeletedAssociation(Inline):
    document_id: int
    document_type: str
    title: str | None = Field(
        description='Its title now (the name of a user for a profile); null: '
        'deleted since.'
    )
    exists: bool = Field(description='The document still exists.')


class DeletedTopic(Inline):
    lang: str
    topic_id: int = Field(description='The topic of the comments, in the forum.')


class DeletedImage(Inline):
    document_id: int
    title: str | None
    filename: str | None


class _DeletionFields(ResponseModel):
    """The fields of a deleted document or locale, in the list and alone."""

    kind: Literal['deleted']
    id: int = Field(description='The id of the deletion (not of the document).')
    document_id: int
    document_type: str = Field(description='The document type, e.g. `r`.')
    lang: str | None = Field(
        description='The language of a deleted locale; null: the whole document.'
    )
    title: str | None
    author: UserSummary | None = Field(
        description='Who wrote the first version of the document (of the '
        'locale, for a locale).'
    )
    created_at: datetime.datetime | None
    fields: JsonObject = Field(
        description='A few fields of the document, depending on its type '
        '(`activities`, `date_start`...).'
    )
    deleted_at: datetime.datetime
    deleted_by: UserSummary | None
    expires_at: datetime.datetime = Field(
        description='When the deletion can no longer be undone.'
    )
    restored_at: datetime.datetime | None


class DeletedDocumentSummary(_DeletionFields):
    """A deleted document or locale, as listed."""

    deleted_images: int = Field(
        description='The personal images deleted with the document.'
    )


class MergeCounts(Inline):
    associations_moved: int
    associations_removed: int
    favourites_moved: int
    favourites_removed: int
    routes: int = Field(description='The routes whose main waypoint was the source.')
    redirected: int = Field(
        description='The documents merged into the source before, redirected to '
        'the target.'
    )
    files: int = Field(description='The files of a source image.')


class EarlierMerge(Inline):
    id: int = Field(description='The id of the merge.')
    document_id: int = Field(description='Its source.')
    title: str | None
    target_document_id: int


class MergedDocumentSummary(ResponseModel):
    """A merge that can be undone, as listed with the deletions."""

    kind: Literal['merged']
    id: int = Field(
        description='The id of the merge (`POST /documents/merged/{id}/unmerge`).'
    )
    document_id: int = Field(description='The source, merged into the target.')
    document_type: str = Field(description='The document type, e.g. `r`.')
    lang: None
    title: str | None = Field(description='The title of the source.')
    author: UserSummary | None = Field(description='Who wrote the source.')
    target_document_id: int
    target_title: str | None
    deleted_at: datetime.datetime = Field(description='When it was merged.')
    deleted_by: UserSummary | None = Field(description='Who merged it.')
    expires_at: datetime.datetime = Field(
        description='When the merge can no longer be undone.'
    )
    counts: MergeCounts
    earlier_merges: list[EarlierMerge] = Field(
        description='The merges into the source before, listed once this one is '
        'undone, the nearest first.'
    )


class DeletedDocuments(ResponseModel):
    """The deletions and merges that can be undone, the last first."""

    total: int
    documents: list[
        Annotated[
            DeletedDocumentSummary | MergedDocumentSummary,
            Field(discriminator='kind'),
        ]
    ]


class DeletedDocument(_DeletionFields):
    """A deleted document or locale: its history, links and the rows kept."""

    locales: list[DeletedLocale]
    last_edited_by: UserSummary | None
    last_edited_at: datetime.datetime | None
    versions: int
    contributors: list[UserSummary]
    associations: list[DeletedAssociation] = Field(
        description='The documents it was linked to, as they are now.'
    )
    topics: list[DeletedTopic]
    merged_document_ids: list[int] = Field(
        description='The documents merged into it, deleted with it.'
    )
    deleted_images: list[DeletedImage] = Field(
        description='The personal images deleted with the document.'
    )
    rows: dict[str, int] = Field(description='The rows kept, by table.')


class Restored(ResponseModel):
    """A deleted document or locale restored."""

    document_id: int
    lang: str | None = Field(description='The locale restored; null: the document.')
    skipped: dict[str, int] = Field(
        description='The rows not restored, by table: their other end was '
        'deleted since (associations, favourites...).'
    )
    missing_files: list[str] = Field(
        description='The image files the image service could not restore.'
    )


class Unmerged(ResponseModel):
    """A merge undone."""

    source_document_id: int
    target_document_id: int
    skipped: dict[str, int] = Field(
        description='What could not be moved back (changed since the merge) or '
        'inserted again, by kind.'
    )
    missing_files: list[str] = Field(
        description='The image files the image service could not restore.'
    )


# the images


class OrphanedImages(Inline):
    collaborative: int
    personal: int
    copyright: int


class DeletionImages(ResponseModel):
    """What deleting a document does to the images and texts linked to it."""

    deleted: int = Field(description='The personal images deleted with it.')
    orphaned: OrphanedImages = Field(
        description='The images then linked to no document, by type.'
    )
    embedded_in: list[LinkingDocument] = Field(
        description='The texts showing it ([img=ID]), for an image: they break.'
    )
    linked_from: list[LinkingDocument] = Field(
        description='The texts linking to it ([[type/ID|label]], an address): '
        'they break.'
    )


class LastUnlink(TitledDocument):
    """The last link removed from an image: the document, who and when."""

    by: UserSummary | None
    at: datetime.datetime


class OrphanImage(Inline):
    document_id: int
    filename: str
    image_type: str | None
    title: str | None
    created_at: datetime.datetime | None
    author: UserSummary | None
    last_unlink: LastUnlink | None = Field(description='null: not known.')
    embedded_in: list[LinkingDocument] = Field(
        description='The texts showing it ([img=ID]).'
    )
    linked_from: list[LinkingDocument] = Field(
        description='The texts linking to it ([[images/ID|label]], an address).'
    )


class OrphanImages(ResponseModel):
    """The images linked to no document, the last created first."""

    total: int
    images: list[OrphanImage]


class BrokenEmbed(LinkingDocument):
    """An image shown in a text ([img=ID]) that does not show."""

    image_id: int
    reason: Literal['not_image', 'deleted', 'missing'] = Field(
        description='`not_image`: the id of another type of document, '
        '`deleted`: an image deleted that can be restored, `missing`: no such '
        'image.'
    )
    image_document_type: str | None = Field(
        description='The type of the document of this id, when not an image.'
    )
    image_document_title: str | None
    deleted: Deletion | None


class BrokenEmbeds(ResponseModel):
    """The images shown in texts that do not show, the restorable first."""

    total: int
    embeds: list[BrokenEmbed]


class DuplicateDocument(TitledDocument):
    """A document an image is linked to."""


class DuplicateText(TitledDocument):
    """A text showing or linking an image (or an image merged into it)."""

    lang: str
    image_id: int = Field(description='The image it shows: this one, or one merged.')


class DuplicateImage(Inline):
    document_id: int
    filename: str
    image_type: str | None
    title: str | None
    file_size: int | None
    width: int | None
    height: int | None
    date_time: datetime.datetime | None = Field(description='The EXIF date.')
    camera_name: str | None
    created_at: datetime.datetime | None
    author: UserSummary | None
    documents: list[DuplicateDocument] = Field(
        description='The documents it is linked to.'
    )
    embedded_in: list[DuplicateText] = Field(
        description='The texts showing it ([img=ID]).'
    )
    linked_from: list[DuplicateText] = Field(
        description='The texts linking to it ([[images/ID|label]], an address).'
    )


class DuplicateSet(Inline):
    same_document: bool = Field(
        description='Two of the images are linked to the same document.'
    )
    images: list[DuplicateImage]


class DuplicateImages(ResponseModel):
    """The sets of duplicate images, the last uploaded first."""

    total: int
    sets: list[DuplicateSet]


class DismissedDuplicates(ResponseModel):
    dismissed: int = Field(description='The pairs of images dismissed.')


class RotatedImage(ResponseModel):
    filename: str = Field(description='The new file of the image.')


# the links of the texts


class BrokenLink(LinkingDocument):
    """A link of a text ([[type/id|label]], an address) whose page does not show."""

    target_id: int
    target_type: str = Field(description='The type as written: `routes`, `summits`...')
    is_url: bool = Field(description='Written as an address of the site.')
    reason: Literal['deleted', 'missing', 'unknown_type', 'wrong_type'] = Field(
        description='`deleted`: a document deleted that can be restored, '
        '`missing`: no such document, `unknown_type`: a type the site does not '
        'have, `wrong_type`: not the type of the document.'
    )
    target_document_type: str | None = Field(
        description='The type of the document of this id, when it exists.'
    )
    target_document_title: str | None
    target_document_title_prefix: str | None
    deleted: Deletion | None


class BrokenLinks(ResponseModel):
    """The broken links of the collaborative documents, the restorable first."""

    total: int
    links: list[BrokenLink]


class SiteLinkRewrite(Inline):
    lang: str
    field: str = Field(description='The text: `description`, `summary`...')
    address: str = Field(description='The address written.')
    link: str = Field(description='What it becomes: `type/id`.')


class SiteAddressLeft(Inline):
    lang: str
    field: str
    address: str
    reason: Literal['missing', 'unsafe', 'not_understood'] = Field(
        description='`missing`: no such document, `unsafe`: its text cannot be '
        'rewritten safely, `not_understood`: another page of the site, written '
        'oddly...'
    )


class SiteAddressDocument(TitledDocument):
    """A collaborative document writing links to the site as addresses."""

    rewrites: list[SiteLinkRewrite] = Field(
        description='The links its texts would get.'
    )
    unsafe: list[str] = Field(
        description='The languages whose texts are left as they are (to edit by hand).'
    )
    manual: list[SiteAddressLeft] = Field(
        description='The addresses left as they are, to look at.'
    )


class SiteAddresses(ResponseModel):
    """The collaborative documents writing links to the site as addresses."""

    total: int
    documents: list[SiteAddressDocument]


class SiteAddressesRewritten(ResponseModel):
    document_id: int
    rewritten: int = Field(
        description='The links rewritten; 0: none was safe (no new version).'
    )
    unsafe: list[str] = Field(
        description='The languages whose texts are left as they are.'
    )


class DocumentLink(ResponseModel):
    """A document as a [[type/id|label]] links it."""

    document_id: int = Field(
        description='The document shown: the one asked, or the target of its merge.'
    )
    link: str = Field(description='`type/id`, e.g. `routes/123`.')
    document_type: str = Field(description='The document type, e.g. `r`.')
    title: str | None = Field(
        description='In the language asked if it has a title there, else in the '
        'first of the default languages.'
    )
    title_prefix: str | None = Field(
        description='The title of the main waypoint of a route.'
    )
