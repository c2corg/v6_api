"""The comment of the versions written from the suggestions."""

from c2corg_api.linksuggest.comments import MESSAGES, comment
from c2corg_api.models.common.attributes import default_langs


def test_every_language():
    assert set(MESSAGES) == set(default_langs)


def test_comment():
    assert comment('fr', {'add': 3}) == 'Liens internes ajoutés : 3'
    assert comment('en', {'add': 2, 'remove': 1}) == (
        'Internal links added: 2; Duplicate internal links removed: 1'
    )
    assert comment('fr', {'retarget': 1, 'add': 1}) == (
        'Liens internes ajoutés : 1 ; Liens internes corrigés : 1'
    )
    assert comment('de', {'add': 0, 'remove': 1}) == (
        'Doppelte interne Links entfernt: 1'
    )
    # a language the site may add later: in English
    assert comment('xx', {'add': 1}) == 'Internal links added: 1'
