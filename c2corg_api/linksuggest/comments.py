"""The comment of a version written from the suggestions, in the text's language.

Counts only (docs/link-suggestions.md): the history and the recent changes
show what the link processing did, in the language of the locale changed. A
fixed text, so that it can be recognized (and filtered) there.
"""

ADD, RETARGET = 'add', 'retarget'
# a link applied, taken back by the moderator
UNDO = 'undo'

MESSAGES = {
    'fr': {
        ADD: 'Liens internes ajoutés : {n}',
        RETARGET: 'Liens internes corrigés : {n}',
        UNDO: 'Liens internes annulés : {n}',
    },
    'en': {
        ADD: 'Internal links added: {n}',
        RETARGET: 'Internal links corrected: {n}',
        UNDO: 'Internal links undone: {n}',
    },
    'it': {
        ADD: 'Link interni aggiunti: {n}',
        RETARGET: 'Link interni corretti: {n}',
        UNDO: 'Link interni annullati: {n}',
    },
    'de': {
        ADD: 'Interne Links hinzugefügt: {n}',
        RETARGET: 'Interne Links korrigiert: {n}',
        UNDO: 'Interne Links rückgängig gemacht: {n}',
    },
    'es': {
        ADD: 'Enlaces internos añadidos: {n}',
        RETARGET: 'Enlaces internos corregidos: {n}',
        UNDO: 'Enlaces internos deshechos: {n}',
    },
    'ca': {
        ADD: 'Enllaços interns afegits: {n}',
        RETARGET: 'Enllaços interns corregits: {n}',
        UNDO: 'Enllaços interns desfets: {n}',
    },
    'eu': {
        ADD: 'Barne-estekak gehituta: {n}',
        RETARGET: 'Barne-estekak zuzenduta: {n}',
        UNDO: 'Barne-estekak desegin: {n}',
    },
    'sl': {
        ADD: 'Dodane notranje povezave: {n}',
        RETARGET: 'Popravljene notranje povezave: {n}',
        UNDO: 'Razveljavljene notranje povezave: {n}',
    },
    'zh': {
        ADD: '已添加内部链接：{n}',
        RETARGET: '已更正内部链接：{n}',
        UNDO: '已撤销内部链接：{n}',
    },
}
SEPARATOR = {'fr': ' ; ', 'zh': '；'}


def comment(lang, counts):
    """Return the comment of a version: {action: count} in the language `lang`."""
    messages = MESSAGES.get(lang, MESSAGES['en'])
    parts = [
        messages[action].format(n=counts[action])
        for action in (ADD, RETARGET, UNDO)
        if counts.get(action)
    ]
    return SEPARATOR.get(lang, '; ').join(parts)
