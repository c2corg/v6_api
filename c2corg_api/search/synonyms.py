"""The synonyms of the search analyzers (see `analysis_settings` in mapping.py).

Applied at search time only: the index keeps the words as the titles write them,
the query is expanded ("st jean" also looks for "saint jean", and the other way
round). One rule is a list of equivalent words, a multi-word one is a phrase.
They live in Elasticsearch as synonym sets (`SYNONYM_SETS`), that the filters of
the search analyzers name (es_mappings/settings.json): the sets are written before
an index is created, and `update_es_synonyms` writes a change of the rules to the
live indices, without a reindex.
"""

import time

from elasticsearch import ApiError, NotFoundError

# the abbreviations of the titles, searched in the whole-word title fields (not the
# ngram one: "saint" would be a prefix of "st", and find "Stelvio")
ABBREVIATIONS = [
    'st, saint',
    'ste, sainte',
    'mt, mont',
    'pte, pointe',
    'ag, aig, aiguille',
    'ref, refuge',
]

# the orientations ("Face N", "Arête SE"), only in the `raw` fields: `n`, `s`, `e`
# and `est` are stop words of the other fields. The two-word ones come first in
# the file: the longest rule wins. One way for the single letters and the words
# of other languages ("no", "se"...): a word typed looks for its abbreviations,
# a letter typed ("o", on its way to "Olan") is only a letter.
ORIENTATIONS = [
    f'{words} => {words}' + (f', {abbreviations}' if abbreviations else '')
    for words, abbreviations in (
        ('nord ouest, northwest, north west, nw', 'no'),
        ('nord est, northeast, north east, ne', ''),
        ('sud ouest, southwest, south west, sw', 'so'),
        ('sud est, southeast, south east, se', ''),
        ('nord, north', 'n'),
        ('sud, south', 's'),
        ('est, east', 'e'),
        ('ouest, west', 'w, o'),
    )
]

# the synonym sets of the cluster, by the name the filters of the analyzers give them
SYNONYM_SETS = {
    'c2corg-abbreviations': ABBREVIATIONS,
    'c2corg-raw-synonyms': ABBREVIATIONS + ORIENTATIONS,
}


# Elasticsearch creates the index of the sets with the first set. Until it can be
# searched, the reads and the writes of the sets, which search it, answer 503 (to
# another process than the one writing that first set, such as a test worker):
# made again for 30 s, a loaded machine takes seconds
_ATTEMPTS = 60
_DELAY = 0.5


def _when_searchable(request, **kwargs):
    """Return the answer of `request`, sent again while it is refused with a 503."""
    for attempt in range(1, _ATTEMPTS + 1):
        try:
            return request(**kwargs)
        except ApiError as error:
            if error.meta.status != 503 or attempt == _ATTEMPTS:
                raise
            time.sleep(_DELAY)


def _rules(client, name):
    try:
        response = _when_searchable(client.synonyms.get_synonym, id=name, size=10000)
    except NotFoundError:
        return None
    # in the order of their ids, which keep the order of the rules
    return [rule['synonyms'] for rule in response['synonyms_set']]


def put_synonym_sets(client):
    """Write the synonym sets to Elasticsearch, return the names of the changed ones.

    A set that changes reloads the analyzers of the indices that use it: the
    searches use the new rules at once. An unchanged set is not written.
    """
    changed = []
    for name, rules in SYNONYM_SETS.items():
        if _rules(client, name) != rules:
            synonyms_set = [
                {'id': f'{number:04d}', 'synonyms': rule}
                for number, rule in enumerate(rules)
            ]
            # idempotent: the whole set is replaced
            _when_searchable(
                client.synonyms.put_synonym, id=name, synonyms_set=synonyms_set
            )
            changed.append(name)
    return changed
