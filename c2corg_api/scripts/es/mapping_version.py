#!/usr/bin/env python
"""Shows, or records, the version of the mapping of the ElasticSearch indices.

The version (`ES_MAPPING_VERSION` of search/index_meta.py) is written in the `_meta`
of the indices when they are created, and bumped when a change of the mapping needs
a reindex. The deployment compares the one of the live indices with the one of the
code (`c2corg_api_preflight --check-es-mapping`).

Usage: es_mapping_version <config_uri> [--bootstrap] [var=value]

  (nothing)    prints the version of the code and the one of the live indices
  --bootstrap  records the version of the code in the live indices that have none
               (created before the version existed), WITHOUT a reindex: only when the
               mapping of the live indices is known to be the one of the code. The
               indices that have a version are left alone.

Exit status 0, or 1 if the indices have no version (without --bootstrap).
"""

import logging
import sys

from c2corg_api.config import get_appsettings, parse_vars, setup_logging
from c2corg_api.search import configure_es_from_config
from c2corg_api.search.index_meta import (
    ES_MAPPING_VERSION,
    bootstrap_mapping_version,
    get_mapping_version,
)


def main(argv=sys.argv):
    flags = {arg for arg in argv[1:] if arg.startswith('--')}
    args = [arg for arg in argv[1:] if not arg.startswith('--')]
    if not args or not flags <= {'--bootstrap'}:
        print(__doc__)
        sys.exit(64)

    setup_logging(args[0])
    logging.getLogger('elasticsearch').setLevel(logging.ERROR)
    configure_es_from_config(get_appsettings(args[0], options=parse_vars(args[1:])))

    if '--bootstrap' in flags:
        written = bootstrap_mapping_version()
        if written:
            print(f'Version {ES_MAPPING_VERSION} recorded in: {", ".join(written)}')
        else:
            print('Nothing to do: the indices have a version (or do not exist)')

    live = get_mapping_version()
    print(f'Mapping version of the code: {ES_MAPPING_VERSION}')
    print(f'Mapping version of the indices: {live if live is not None else "none"}')
    if live is None:
        sys.exit(1)


if __name__ == '__main__':
    main()
