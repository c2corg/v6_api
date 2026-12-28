import logging
import os
import sys
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from sqlalchemy import engine_from_config
from sqlalchemy.orm.session import sessionmaker

from c2corg_api.config import (
    get_appsettings,
    parse_vars,
    setup_logging,
)
from c2corg_api.models import commit_or_rollback, document_types, es_sync
from c2corg_api.models.document import Document
from c2corg_api.scripts.es import sync
from c2corg_api.scripts.es.es_batch import ElasticBatch
from c2corg_api.search import (
    configure_es_from_config,
    elasticsearch_config,
    index_name,
    search_documents,
    sync_status,
)


def usage(argv):
    cmd = os.path.basename(argv[0])
    print(f'usage: {cmd} <config_uri> [var=value]\n(example: "{cmd} development.ini")')
    sys.exit(1)


def main(argv=sys.argv):
    if len(argv) < 2:
        usage(argv)
    config_uri = argv[1]
    options = parse_vars(argv[2:])
    setup_logging(config_uri)
    logging.getLogger('sqlalchemy.engine').setLevel(logging.ERROR)
    settings = get_appsettings(config_uri, options=options)
    engine = engine_from_config(settings, 'sqlalchemy.', hide_parameters=True)
    Session = sessionmaker()  # noqa
    session = Session(bind=engine)
    configure_es_from_config(settings)

    batch_size = int(settings.get('elasticsearch.batch_size.fill_index', 1000))

    with commit_or_rollback(session):
        fill_index(session, batch_size)


class FillResult(NamedTuple):
    # number of documents sent to ElasticSearch
    count: int
    # database time taken before reading the documents: everything modified
    # since then has to be replayed by the syncer
    sync_date: datetime
    # the same count, by document type
    counts: dict | None = None


def fill_index(session, batch_size=1000, index_names=None, mark_updated=True):
    """Index every document.

    By default the indices of the document types are filled in place.
    `index_names` (document type -> index) targets other indices (see
    `reindex.py`). The filled indices record the `sync_date` as their sync
    progress (search/sync_status.py) unless `mark_updated=False`.
    """
    client = elasticsearch_config['client']
    index_names = index_names or {t: index_name(t) for t in search_documents}

    status = {'start_time': datetime.now(UTC), 'last_progress_update': None}

    _, date_now = es_sync.get_status(session)

    total = session.query(Document).filter(Document.redirects_to.is_(None)).count()

    def progress(count, total_count):
        if status['last_progress_update'] is None or status[
            'last_progress_update'
        ] + timedelta(seconds=1) < datetime.now(UTC):
            print(f'{count} of {total_count}')
            status['last_progress_update'] = datetime.now(UTC)

    batch = ElasticBatch(client, batch_size)
    count = 0
    counts = dict.fromkeys(index_names, 0)
    with batch:
        for doc_type in document_types:
            logging.info(f'Importing document type {doc_type}')

            documents = sync.get_documents(
                session, doc_type, batch_size, ignore_redirects=True
            )
            for search_document in sync.to_search_documents(
                session, doc_type, documents, index_names[doc_type], batch_size
            ):
                batch.add(search_document)

                count += 1
                counts[doc_type] += 1
                progress(count, total)

    if mark_updated:
        sync_status.set_last_update(date_now, list(index_names.values()))

    duration = datetime.now(UTC) - status['start_time']
    print(f'Done (duration: {duration})')
    return FillResult(count, date_now, counts)


if __name__ == '__main__':
    main()
