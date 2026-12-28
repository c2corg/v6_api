"""Fill again what the texts of the locales refer to: images, documents, links.

The images are the [img=ID] tags, the document links the [[type/id|label]]
and the full URLs of the site, the external links the other http(s) links (the
videos of YouTube, Vimeo and Dailymotion among them, linkcheck.video).
The API keeps `guidebook.image_embeds`, `guidebook.document_links` and
`guidebook.external_links` up to date when a locale is saved. This script
fills them from the current texts: once after the migrations that create
the tables, and later to repair it (e.g. after a change of the markdown parser,
or of texts written by SQL). It can run while the API runs.
"""

import argparse
import logging
import sys
import time

from sqlalchemy import engine_from_config, or_, select, union
from sqlalchemy.orm import with_polymorphic
from sqlalchemy.sql.sqltypes import String

from c2corg_api.config import get_appsettings, setup_logging
from c2corg_api.models import DBSession, commit_or_rollback, document_types
from c2corg_api.models.document import Document, DocumentLocale
from c2corg_api.models.document_link import DocumentLink
from c2corg_api.models.external_link import ExternalLink
from c2corg_api.models.image_embed import ImageEmbed
from c2corg_api.views.markdown import (
    FIELD_LINKS,
    NOT_MARKDOWN_PROPERTY,
    update_field_links,
    update_text_references,
)

log = logging.getLogger(__name__)


def parse_args(argv):
    parser = argparse.ArgumentParser(
        description='Fill again the images, documents and links the texts refer to.'
    )
    parser.add_argument('config_uri', help='the settings, e.g. production.ini')
    parser.add_argument(
        '--batch-size',
        type=int,
        default=1000,
        help='the locales read and saved at once (one transaction each)',
    )
    return parser.parse_args(argv[1:])


def main(argv=sys.argv):
    args = parse_args(argv)
    setup_logging(args.config_uri)
    logging.getLogger('sqlalchemy.engine').setLevel(logging.WARN)
    settings = get_appsettings(args.config_uri)
    DBSession.configure(bind=engine_from_config(settings, 'sqlalchemy.'))

    start = time.monotonic()
    locales, embeds, links, external = rebuild_text_references(
        DBSession, args.batch_size
    )
    print(
        f'{locales} locales read, {embeds} embeds, {links} document links and '
        f'{external} external links stored, in {time.monotonic() - start:.0f} s'
    )


def rebuild_text_references(session, batch_size=1000):
    """Store the embeds and links of every locale; return the counts."""
    # (locales read, embeds, document links and external links stored). The
    # locales read: the ones whose texts have "[img=", "[[", "://" or "www.", and the
    # ones that have embeds or links stored (their texts may have lost them).
    # Each batch is a transaction, recomputed from the texts as they are then.
    ids = sorted(session.execute(_candidate_locale_ids()).scalars())
    log.info(f'{len(ids)} locales to read')
    locales = with_polymorphic(DocumentLocale, '*')
    for start in range(0, len(ids), batch_size):
        batch = ids[start : start + batch_size]
        with commit_or_rollback(session):
            # links found again, not added now: no date (the dates kept)
            update_text_references(
                session.query(locales).filter(locales.id.in_(batch)).all(),
                record_new=False,
            )
        session.expunge_all()
        log.info(f'{start + len(batch)} / {len(ids)} locales')
    _rebuild_field_links(session, batch_size)
    embeds = session.query(ImageEmbed).count()
    links = session.query(DocumentLink).count()
    external = session.query(ExternalLink).count()
    return len(ids), embeds, links, external


def _candidate_locale_ids():
    """Select the ids of the locales that have or had images or links."""
    base = DocumentLocale.__table__
    joined = base
    tables = set()
    conditions = []
    for mapper in DocumentLocale.__mapper__.self_and_descendants:
        table = mapper.local_table
        if table in tables:
            continue
        tables.add(table)
        if table is not base:
            joined = joined.outerjoin(table, table.c.id == base.c.id)
        # the texts cooked, as views.markdown.get_locale_references reads them
        conditions += [
            condition
            for column in table.columns
            if isinstance(column.type, String)
            and column.key not in NOT_MARKDOWN_PROPERTY
            and column.key != 'type'
            for condition in (
                column.like('%[img=%'),
                column.like('%[[%'),
                column.like('%://%'),
                # as the parser: WWW. too
                column.ilike('%www.%'),
            )
        ]
    with_tags = select(base.c.id).select_from(joined).where(or_(*conditions))
    embeds = select(ImageEmbed.document_locale_id)
    links = select(DocumentLink.document_locale_id)
    # (the links of the address fields have no locale)
    external = select(ExternalLink.document_locale_id).where(
        ExternalLink.document_locale_id.isnot(None)
    )
    return union(with_tags, embeds, links, external)


def _rebuild_field_links(session, batch_size):
    """Store the links of the address fields (the site of a hut...), no date."""
    # the documents of the types with such fields that have one, or had one
    ids = set()
    for document_type in FIELD_LINKS:
        model = document_types[document_type]
        for field in FIELD_LINKS[document_type]:
            column = getattr(model, field)
            ids.update(
                session.execute(
                    # any value: a bare domain (refuge.example) is a link too
                    # (views.markdown.field_url); a text is skipped there
                    select(model.document_id).where(column.isnot(None), column != '')
                ).scalars()
            )
    ids.update(
        session.execute(
            select(ExternalLink.document_id).where(ExternalLink.field.isnot(None))
        ).scalars()
    )
    ids = sorted(ids)
    log.info(f'{len(ids)} documents with an address field to read')
    for start in range(0, len(ids), batch_size):
        batch = ids[start : start + batch_size]
        with commit_or_rollback(session):
            update_field_links(
                session.query(Document).filter(Document.document_id.in_(batch)).all(),
                record_new=False,
            )
        session.expunge_all()


if __name__ == '__main__':
    main()
