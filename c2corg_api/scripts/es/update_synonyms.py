"""Write the synonyms of search/synonyms.py to Elasticsearch, without a reindex.

The search analyzers of the live indices reload the changed synonym sets: the
searches use the new rules at once.

Usage: update_es_synonyms <config>.ini
"""

import sys

from c2corg_api.config import get_appsettings, parse_vars, setup_logging
from c2corg_api.search import configure_es_from_config, elasticsearch_config
from c2corg_api.search.synonyms import put_synonym_sets


def main(argv=sys.argv):
    if len(argv) < 2:
        print(f'Usage: {argv[0]} <config_uri> [var=value]')
        sys.exit(1)
    config_uri = argv[1]
    setup_logging(config_uri)
    settings = get_appsettings(config_uri, options=parse_vars(argv[2:]))
    configure_es_from_config(settings)
    changed = put_synonym_sets(elasticsearch_config['client'])
    print(f'Updated: {", ".join(changed)}' if changed else 'Already up to date')


if __name__ == '__main__':
    main()
