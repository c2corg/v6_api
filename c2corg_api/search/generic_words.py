"""The generic words of a title search: nouns of relief, small words.

"Mont Buet" must find "Le Buet": the word that tells the documents apart is
"Buet", "Mont" only says what kind of place it is, and each language and each
author spells it differently (mont, pic, aiguille, refuge, cabane...). When
the strict search finds nothing good, these words become optional.

Adjectives (grand, petit, blanc, verte...) are NOT generic: they tell
documents apart ("Grand Veymont", "Petit Veymont").
"""

import unicodedata

# The articles and the prepositions: generic, and also optional where the other
# words are required (the context of the documents, see search/context.py).
# Compared after `fold`.
SMALL_WORDS = frozenset(
    {
        'le', 'la', 'les', 'l', 'un', 'une', 'de', 'du', 'des', 'd', 'di',
        'del', 'della', 'dei', 'delle', 'dello', 'degli', 'dell', 'el',
        'los', 'las', 'lo', 'il', 'gli', 'en', 'au', 'aux', 'et', 'e', 'y',
        'the', 'of', 'and', 'der', 'die', 'das', 'den', 'dem', 'von', 'vom',
        'zum', 'zur', 'am', 'im', 'sur', 'sous', 'al', 'dal', 'da', 'dels',
        'par', 'dans', 'avec', 'depuis', 'vers', 'per', 'por', 'con', 'mit',
        'by', 'from', 'with',
    }
)  # fmt: skip

# Compared after `fold` (lowercase, no accent): "tête" is written "tete" here.
# fr, it, es, de, en and ca, without the names of the places themselves.
GENERIC_WORDS = frozenset(
    {
        # summits
        'mont', 'monte', 'monti', 'mount', 'mountain', 'mt', 'mte', 'pic',
        'pico', 'picos', 'piz', 'pizzo', 'uja', 'pointe', 'pointes', 'pte', 'punta',
        'puntas', 'pk', 'peak', 'cime', 'cimes', 'cima', 'sommet', 'sommets',
        'summit', 'tete', 'testa', 'cabeza', 'aiguille', 'aiguilles', 'dent',
        'dents', 'denti', 'diente', 'roc', 'rocs', 'roche', 'roches',
        'rocher', 'rochers', 'rocca', 'roca', 'montagne', 'montagnes',
        'montagna', 'montana', 'montanya', 'massif', 'massiccio', 'macizo',
        'berg', 'calanque', 'calanques', 'gorge', 'gorges', 'vallee',
        'vallon', 'val', 'valle', 'vall', 'combe', 'cirque',
        # access
        'parking',
        # passes
        'col', 'cols', 'colle', 'collado', 'coll', 'passo', 'pass', 'pas',
        'port', 'puerto', 'breche', 'brecha',
        # huts
        'refuge', 'refuges', 'refugi', 'refugio', 'rifugio', 'cabane',
        'cabanes', 'cabana', 'capanna', 'hutte', 'huette', 'hut', 'bivouac',
        'bivacco', 'vivac',
        # water, ice, ridges
        'lac', 'lacs', 'lago', 'llac', 'estany', 'glacier', 'glaciers',
        'ghiacciaio', 'glaciar', 'gletscher', 'crete', 'cretes', 'arete',
        'aretes', 'cresta', 'crestes', 'grat',
    }
) | SMALL_WORDS  # fmt: skip


def fold(word):
    """Return the word in lowercase and without accents."""
    decomposed = unicodedata.normalize('NFKD', word.lower())
    return ''.join(c for c in decomposed if not unicodedata.combining(c))


def is_generic(word):
    """Tell whether a word of a title only says what kind of place it is."""
    return fold(word) in GENERIC_WORDS


def is_small_word(word):
    """Tell whether a word is an article or a preposition ("de", "la", "von")."""
    return fold(word) in SMALL_WORDS
