import pytest

from c2corg_api.linkcheck.labels import is_other_site_label


@pytest.mark.parametrize(
    ('label', 'url', 'other'),
    [
        # another site
        ('27crags.com', 'https://thetopo.com/crags/ceuse', True),
        ('www.pbgp.it', 'https://www.pngp.it', True),
        ('https://lanochedelloro.com/a.html', 'https://rocacalenta.com/b.jpg', True),
        ('trusted.org', 'http://spam.example/', True),
        # the same site
        ('example.com', 'http://example.com/topo', False),
        ('www.example.com', 'https://example.com/', False),
        ('On-Ice.it', 'http://www2.on-ice.it/onice/x', False),
        ('aozeleznicar.org', 'https://vodnicki.aozeleznicar.org/vodnik', False),
        (
            'ardesca-escalade.blogspot.fr',
            'https://ardesca-escalade.blogspot.com/',
            False,
        ),
        ('escaladaenroca.com', 'http://www.escaladaenroca.com.ar/x', False),
        ('https://treketvoyages.com', 'https://treketvoyages.wordpress.com', False),
        # the archived copy of the address it says
        (
            'http://www.sportorco.it/ca',
            'https://web.archive.org/web/20110521080602/https://www.sportorco.it/ca',
            False,
        ),
        # no address: a name with a dot, a file, words
        ('G.Abert', 'https://abert.fr/gallerie', False),
        ('topo.pdf', 'https://example.com/topo.pdf', False),
        ('the topo on example.org', 'https://example.com/', False),
        ('', 'https://example.com/', False),
        (None, 'https://example.com/', False),
    ],
)
def test_is_other_site_label(label, url, other):
    assert is_other_site_label(label, url) is other
