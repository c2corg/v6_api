import io
import json
import urllib.error

import links
import pytest
from links import add_links, final_url, is_line_page, network_sites


@pytest.mark.parametrize(
    'url, ref, expected',
    [
        ('https://tcl.fr/lignes/bus-44', '44', True),
        ('https://x.fr/lignes/y02-annemasse-sixt', 'Y02', True),
        ('https://x.fr/ligne/S-31C.pdf', 'S31C', True),
        ('https://x.fr/ligne?code=T%2052', 'T52', True),
        # the number of something else
        ('https://x.fr/264-haute-savoie.htm', 'Y94', False),
        ('https://x.fr/lignes/bus-144', '44', False),
        ('https://x.fr/', '1', False),
        ('https://x.fr/ligne-1', None, False),
        ('javascript:alert(1)', '1', False),
        (None, '1', False),
    ],
)
def test_the_page_of_a_line_has_its_number(url, ref, expected):
    assert is_line_page(url, ref) is expected


def line(ref, website=None, network='Cars'):
    properties = {'ref': ref, 'network': network}
    return {**properties, 'website': website} if website else properties


def test_the_site_of_a_network_is_the_one_of_most_of_its_lines():
    lines = [
        line('1', 'https://cars.fr/ligne-1'),
        line('2', 'https://www.cars.fr/ligne-2'),
        line('3', 'https://other.fr/3'),
        line('4'),
        # a single link proves nothing, nor a site that all of them use
        line('5', 'https://alone.fr/5', 'Alone'),
        line('6', 'https://transitapp.com/6', 'Shared'),
        line('7', 'https://transitapp.com/7', 'Shared'),
    ]

    assert network_sites(lines) == {'Cars': 'https://cars.fr/'}


def test_only_the_pages_that_still_exist_are_kept():
    answers = {
        'https://cars.fr/ligne-1': 'https://cars.fr/ligne-1',
        'https://cars.fr/ligne-2': None,
        # sent to the list of all the lines
        'https://cars.fr/ligne-3': 'https://cars.fr/lignes',
    }
    asked = []

    def fetch(url):
        asked.append(url)
        return answers[url]

    lines = [line(ref, f'https://cars.fr/ligne-{ref}') for ref in '123']
    lines += [line('4', 'https://cars.fr/contact'), line('5')]
    add_links(lines, fetch)

    assert [item.get('website') for item in lines] == [
        'https://cars.fr/ligne-1',
        None,
        None,
        None,
        None,
    ]
    assert {item['network_website'] for item in lines} == {'https://cars.fr/'}
    # not the page that is not the one of a line
    assert sorted(asked) == sorted(answers)


@pytest.mark.parametrize('status, kept', [(404, False), (410, False), (403, True)])
def test_only_a_page_that_is_gone_is_left_out(monkeypatch, status, kept):
    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, status, '', {}, io.BytesIO())

    monkeypatch.setattr(links.urllib.request, 'urlopen', refuse)
    assert final_url('https://x.fr/1') == ('https://x.fr/1' if kept else None)


def test_a_site_that_is_down_proves_nothing(monkeypatch):
    def down(request, timeout):
        raise urllib.error.URLError('timed out')

    monkeypatch.setattr(links.urllib.request, 'urlopen', down)
    assert final_url('https://x.fr/1') == 'https://x.fr/1'


def test_the_file_is_rewritten_with_the_links(tmp_path, monkeypatch):
    path = tmp_path / 'lines.geojsonl'
    features = [
        {'type': 'Feature', 'properties': line(ref, url), 'geometry': {'type': 'Point'}}
        for ref, url in (('1', 'https://cars.fr/1'), ('2', 'https://cars.fr/2'))
    ]
    path.write_text('\n'.join(json.dumps(feature) for feature in features) + '\n')
    monkeypatch.setattr(
        links,
        'add_links',
        lambda lines: [item.pop('website') for item in lines if item['ref'] == '2'],
    )

    links.main(str(path))

    written = [json.loads(row) for row in path.read_text().splitlines()]
    assert [row['properties'].get('website') for row in written] == [
        'https://cars.fr/1',
        None,
    ]
    assert all(row['geometry'] for row in written)
