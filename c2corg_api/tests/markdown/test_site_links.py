import pytest

from c2corg_api.markdown.site_links import rewrite_site_links, site_links

# 1: a route, 2: a summit written /summits/, 3: merged into 4, 9: missing
LINKS = {1: ('routes', 1), 2: ('waypoints', 2), 3: ('routes', 4), 5: ('outings', 5)}
# the titles of the documents linked (5: none)
TITLES = {1: 'Mont Blanc : Arête [N]', 2: 'Pic', 4: 'Voie'}


def _rewrite(text):
    return rewrite_site_links(text, LINKS.get)[0]


def _rewrite_bare(text):
    return rewrite_site_links(text, LINKS.get, TITLES.get)[0]


@pytest.mark.parametrize(
    ('text', 'expected'),
    [
        (
            '[la voie](https://www.camptocamp.org/routes/1/fr/la-voie)',
            '[[routes/1|la voie]]',
        ),
        ('[v](http://camptocamp.org/routes/1)', '[[routes/1|v]]'),
        ('[v](https://m.camptocamp.org/routes/1/)', '[[routes/1|v]]'),
        # the query dropped (short links have none), the anchor kept
        (
            '[v](https://www.camptocamp.org/routes/1?tab=x#acces)',
            '[[routes/1#acces|v]]',
        ),
        # its real type, the target of a merge, an outing
        ('[s](https://www.camptocamp.org/summits/2/fr)', '[[waypoints/2|s]]'),
        ('[m](https://www.camptocamp.org/routes/3)', '[[routes/4|m]]'),
        ('[o](https://www.camptocamp.org/outings/5/fr/sortie)', '[[outings/5|o]]'),
        ('[a|b](https://www.camptocamp.org/routes/1)', '[[routes/1|a|b]]'),
        (
            'a [x](https://www.camptocamp.org/routes/1) and [y](https://www.camptocamp.org/routes/3)',
            'a [[routes/1|x]] and [[routes/4|y]]',
        ),
    ],
)
def test_rewritten(text, expected):
    assert _rewrite(text) == expected


@pytest.mark.parametrize(
    'text',
    [
        # missing, not a page of a document, other sites
        '[x](https://www.camptocamp.org/routes/9)',
        '[x](https://www.camptocamp.org/routes/1/history/fr)',
        '[x](https://www.camptocamp.org/routes/1/fr/slug/edit)',
        '[x](https://www.camptocamp.org/routes?bbox=1,2,3,4)',
        '[x](https://forum.camptocamp.org/t/1)',
        '[x](https://www.camptocamp.org.example.com/routes/1)',
        # not a type of document of the site, an image
        '[x](https://www.camptocamp.org/notadocument/1)',
        '![x](https://www.camptocamp.org/routes/1)',
        # an uppercase anchor: no [[...]] for it
        '[x](https://www.camptocamp.org/routes/1#Acces)',
        # no label, without titles; raw HTML, a title
        '<https://www.camptocamp.org/routes/1>',
        'https://www.camptocamp.org/routes/1',
        '<a href="https://www.camptocamp.org/routes/1">x</a>',
        '[x](https://www.camptocamp.org/routes/1 "title")',
    ],
)
def test_left_as_written(text):
    assert _rewrite(text) == text


def test_site_links():
    text = (
        '[a](https://www.camptocamp.org/Summits/2) [b](https://camptocamp.org/routes/1)'
    )
    assert site_links(text) == [('summits', 2), ('routes', 1)]
    assert site_links(None) == []


@pytest.mark.parametrize(
    ('text', 'expected'),
    [
        # the title of the document, frozen: brackets dropped
        (
            'voir https://www.camptocamp.org/routes/1/fr/arete.',
            'voir [[routes/1|Mont Blanc : Arête N]].',
        ),
        ('www.camptocamp.org/summits/2#acces', '[[waypoints/2#acces|Pic]]'),
        ('<http://camptocamp.org/routes/3?x=1>', '[[routes/4|Voie]]'),
        ('(https://m.camptocamp.org/routes/1/)', '([[routes/1|Mont Blanc : Arête N]])'),
        # with a label too
        (
            '[s](https://www.camptocamp.org/summits/2) https://www.camptocamp.org/summits/2',
            '[[waypoints/2|s]] [[waypoints/2|Pic]]',
        ),
    ],
)
def test_bare_rewritten(text, expected):
    assert _rewrite_bare(text) == expected


@pytest.mark.parametrize(
    'text',
    [
        # no title, missing, another page, more after the address
        'https://www.camptocamp.org/outings/5',
        'https://www.camptocamp.org/routes/9',
        'https://www.camptocamp.org/routes/1/history/fr',
        'https://www.camptocamp.org/routes/1/fr/slug/edit',
        'https://www.camptocamp.org/routes/1/fr/x/y',
        # not linked by the text: no scheme nor www., in a word, a value,
        # a link label, the address of a link left as it is
        'camptocamp.org/routes/1',
        'xhttps://www.camptocamp.org/routes/1',
        '[url=https://www.camptocamp.org/routes/1]x[/url]',
        '[https://www.camptocamp.org/routes/1 x](https://example.com/)',
        '[x](https://www.camptocamp.org/routes/9)',
        # an uppercase anchor, an unclosed <
        'https://www.camptocamp.org/routes/1#Acces',
        '<https://www.camptocamp.org/routes/1',
    ],
)
def test_bare_left_as_written(text):
    assert _rewrite_bare(text) == text


def test_site_links_bare():
    text = 'https://www.camptocamp.org/Summits/2 et <www.camptocamp.org/routes/1>'
    assert site_links(text) == [('summits', 2), ('routes', 1)]
