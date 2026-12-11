"""The synonyms of the search analyzers (see `analysis_settings` in mapping.py).

Applied at search time only: the index keeps the words as the titles write them,
the query is expanded ("st jean" also looks for "saint jean", and the other way
round). One rule is a list of equivalent words, a multi-word one is a phrase.
They live in the analysis settings of the indices (es_mappings/settings.json), a
test keeps both in step.
"""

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
