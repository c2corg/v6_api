"""The comment of a version written from the suggestions, in the text's language.

Counts only (docs/link-suggestions.md): the history and the recent changes
show what the link processing did, in the language of the locale changed. A
fixed text, so that it can be recognized (and filtered) there.
"""

ADD, REMOVE, RETARGET = 'add', 'remove', 'retarget'
# a link applied, taken back by the moderator
UNDO = 'undo'

MESSAGES = {
    'fr': {
        ADD: 'Liens internes ajoutés : {n}',
        REMOVE: 'Liens internes en double retirés : {n}',
        RETARGET: 'Liens internes corrigés : {n}',
        UNDO: 'Liens internes annulés : {n}',
    },
    'en': {
        ADD: 'Internal links added: {n}',
        REMOVE: 'Duplicate internal links removed: {n}',
        RETARGET: 'Internal links corrected: {n}',
        UNDO: 'Internal links undone: {n}',
    },
    'it': {
        ADD: 'Link interni aggiunti: {n}',
        REMOVE: 'Link interni doppi rimossi: {n}',
        RETARGET: 'Link interni corretti: {n}',
        UNDO: 'Link interni annullati: {n}',
    },
    'de': {
        ADD: 'Interne Links hinzugefügt: {n}',
        REMOVE: 'Doppelte interne Links entfernt: {n}',
        RETARGET: 'Interne Links korrigiert: {n}',
        UNDO: 'Interne Links rückgängig gemacht: {n}',
    },
    'es': {
        ADD: 'Enlaces internos añadidos: {n}',
        REMOVE: 'Enlaces internos duplicados eliminados: {n}',
        RETARGET: 'Enlaces internos corregidos: {n}',
        UNDO: 'Enlaces internos deshechos: {n}',
    },
    'ca': {
        ADD: 'Enllaços interns afegits: {n}',
        REMOVE: 'Enllaços interns duplicats eliminats: {n}',
        RETARGET: 'Enllaços interns corregits: {n}',
        UNDO: 'Enllaços interns desfets: {n}',
    },
    'eu': {
        ADD: 'Barne-estekak gehituta: {n}',
        REMOVE: 'Bikoiztutako barne-estekak kenduta: {n}',
        RETARGET: 'Barne-estekak zuzenduta: {n}',
        UNDO: 'Barne-estekak desegin: {n}',
    },
    'sl': {
        ADD: 'Dodane notranje povezave: {n}',
        REMOVE: 'Odstranjene podvojene notranje povezave: {n}',
        RETARGET: 'Popravljene notranje povezave: {n}',
        UNDO: 'Razveljavljene notranje povezave: {n}',
    },
    'zh': {
        ADD: '已添加内部链接：{n}',
        REMOVE: '已删除重复的内部链接：{n}',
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
        for action in (ADD, REMOVE, RETARGET, UNDO)
        if counts.get(action)
    ]
    return SEPARATOR.get(lang, '; ').join(parts)
