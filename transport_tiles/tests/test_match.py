import json
from collections import Counter

import match
import pytest


def osm_stop(lon, lat, name='Gare'):
    return {
        'type': 'Feature',
        'properties': {'name': name, 'lines': 'A', 'modes': 'bus'},
        'geometry': {'type': 'Point', 'coordinates': [lon, lat]},
    }


def osm_line(ref, stops, coordinates=((6.0, 45.0), (6.1, 45.0)), **properties):
    return {
        'type': 'Feature',
        'properties': {
            'ref': ref,
            'mode': 'bus',
            'network': 'SIBRA',
            'stops': stops,
            **properties,
        },
        'geometry': {'type': 'LineString', 'coordinates': coordinates},
    }


def stop(navitia_id, lon, lat, *line_ids, name='Gare'):
    return match.Stop(navitia_id, name, lon, lat, line_ids)


def line(navitia_id, code, network='Sibra', name='', mode='Bus'):
    return match.Line(navitia_id, code, name, network, mode)


def access(navitia_id, lon, lat, name='Mairie', labels=('Bus A - Line A',)):
    return match.AccessStop(navitia_id, name, 'Sibra', labels, lon, lat)


def matched_stops(features, stops, lines=(), access_stops=()):
    counts = Counter()
    navitia = match.navitia_of(list(stops), list(lines), list(access_stops))
    return list(match.match_stops(features, navitia, access_stops, counts)), counts


def matched_line(feature, stops, lines):
    counts = Counter()
    navitia = match.Navitia(list(stops), list(lines))
    (result,) = match.match_lines([feature], navitia, counts)
    assert 'stops' not in result['properties']
    return result['properties'].get('navitia_id')


# --- stops ---


def test_a_stop_gets_the_id_of_the_stop_area_of_its_name():
    # about 10 m and 80 m
    stops = [
        stop('near', 6.00013, 45.0, name='Mairie'),
        stop('same', 6.001, 45.0, name='Gare Routière'),
    ]
    (found,), counts = matched_stops([osm_stop(6.0, 45.0, 'gare routiere')], stops)

    assert found['properties']['navitia_id'] == 'same'
    assert counts == {'stops': 1, 'stops matched': 1}


def test_the_nearest_stop_area_of_that_name_is_chosen():
    stops = [stop('far', 6.0002, 45.0), stop('near', 6.00005, 45.0)]
    (found,), _ = matched_stops([osm_stop(6.0, 45.0)], stops)

    assert found['properties']['navitia_id'] == 'near'


@pytest.mark.parametrize(
    'name, lon, matched',
    [
        ('Annecy, Gare', 6.0005, True),  # about 40 m
        ('Annecy, Gare', 6.001, False),  # about 80 m
        ('Mairie', 6.0, False),
        ('', 6.0, False),
    ],
)
def test_another_name_is_another_stop(name, lon, matched):
    (found,), counts = matched_stops(
        [osm_stop(6.0, 45.0)], [stop('n:1', lon, 45.0, name=name)]
    )

    assert ('navitia_id' in found['properties']) == matched
    assert match.rates(counts) == {'stops': 100.0 if matched else 0.0}


def test_a_stop_area_of_an_access_waypoint_without_osm_stop_is_added_once():
    # about 110 m away
    stops = [
        stop('n:2', 6.0, 45.001, 'l:a', 'l:b', name='Mairie'),
        stop('n:3', 6.0, 45.002, 'l:a', name='Not near a waypoint'),
    ]
    found, counts = matched_stops(
        [osm_stop(6.0, 45.0)],
        stops,
        [line('l:a', 'A'), line('l:b', 'B')],
        [access('n:2', 6.0, 45.001, labels=('Bus A - Line A', 'Bus B - Line B'))],
    )

    assert len(found) == 2
    assert found[1]['properties'] == {
        'name': 'Mairie',
        'lines': 'A,B',
        'navitia_id': 'n:2',
        'operator': 'Sibra',
        'source': 'navitia',
        'tippecanoe': {'minzoom': 12},
    }
    assert found[1]['geometry']['coordinates'] == [6.0, 45.001]
    assert counts['stops added'] == 1


def test_an_access_stop_already_on_the_map_is_not_added():
    # the two directions of a street: one OSM stop on each side
    stops = [osm_stop(6.0, 45.0), osm_stop(6.0001, 45.0)]
    # outside the regions imported: known by its access waypoint only
    found, _ = matched_stops(
        stops, [], access_stops=[access('n:4', 6.00005, 45.0, 'Gare')]
    )

    assert [f['properties']['navitia_id'] for f in found] == ['n:4', 'n:4']


# --- lines ---

STOPS = [[6.0, 45.0], [6.05, 45.0], [6.1, 45.0]]


def test_a_line_is_the_one_with_its_number_that_serves_its_stops():
    stops = [
        stop('n:1', 6.0, 45.0, 'l:ours', 'l:other', 'l:b'),
        stop('n:2', 6.05, 45.0, 'l:ours', 'l:b'),
        stop('n:3', 6.1, 45.0, 'l:ours', 'l:b'),
    ]
    lines = [line('l:ours', '1'), line('l:other', '1'), line('l:b', 'B')]

    assert matched_line(osm_line('1', STOPS), stops, lines) == 'l:ours'


def on_every_stop(*line_ids):
    return [stop(f'n:{i}', *at, *line_ids) for i, at in enumerate(STOPS)]


def test_the_network_decides_between_two_lines_that_serve_the_same_stops():
    stops = on_every_stop('l:1', 'l:2')
    lines = [line('l:1', '1', 'Sibra Annecy'), line('l:2', '1', 'Réseau urbain')]

    assert matched_line(osm_line('1', STOPS), stops, lines) == 'l:1'
    # nothing tells which one it is
    for network in (None, 'Réseau des transports'):
        feature = osm_line('1', STOPS, network=network)
        assert matched_line(feature, stops, lines) is None


def test_another_network_has_to_serve_nearly_all_the_stops():
    lines = [line('l:1', '1', 'Transports Haute-Savoie')]
    feature = {'ref': '1', 'stops': STOPS, 'network': 'Transports Annecy'}
    stops = on_every_stop('l:1')

    assert matched_line(osm_line(**feature), stops, lines) == 'l:1'
    assert matched_line(osm_line(**feature), stops[:2], lines) is None
    # enough for the same network
    feature['network'] = 'Haute-Savoie'
    assert matched_line(osm_line(**feature), stops[:2], lines) == 'l:1'


@pytest.mark.parametrize(
    'osm_mode, navitia_mode, compatible',
    [
        ('bus', 'Autocar', True),
        ('bus', 'Coach', True),
        ('bus', 'Tramway', False),
        ('bus', 'TER', False),
        ('train', 'TER', True),
        ('train', 'Autocar TER', False),
        ('aerialway', 'Cable car', True),
        ('bus', 'Cable car', False),
        ('subway', 'Métro', True),
        ('ferry', 'Navette maritime', True),
        ('tram', 'A mode never seen', True),
        ('bus', '', True),
    ],
)
def test_a_line_has_a_mode_of_the_same_kind(osm_mode, navitia_mode, compatible):
    lines = [line('l:1', '1', mode=navitia_mode)]
    found = matched_line(
        osm_line('1', STOPS, mode=osm_mode), on_every_stop('l:1'), lines
    )

    assert (found == 'l:1') == compatible


def test_the_same_number_in_another_town_is_not_the_line():
    stops = [stop('n:1', 7.0, 46.0, 'l:1'), stop('n:2', 6.0, 45.0, 'l:b')]
    assert matched_line(osm_line('1', STOPS), stops, [line('l:1', '1')]) is None


def test_one_stop_in_common_is_not_enough():
    stops = [stop('n:1', 6.0, 45.0, 'l:1')]
    assert matched_line(osm_line('1', STOPS), stops, [line('l:1', '1')]) is None


@pytest.mark.parametrize('ref', ['TER 41', '41', 'Ligne 41'])
def test_the_number_may_be_written_with_the_kind_of_line(ref):
    stops = [stop(f'n:{i}', *at, 'l:41') for i, at in enumerate(STOPS)]
    assert matched_line(osm_line(ref, STOPS), stops, [line('l:41', '41')]) == 'l:41'


def test_a_line_without_stops_in_osm_is_found_by_its_drawing():
    stops = [stop(f'n:{i}', *at, 'l:1') for i, at in enumerate(STOPS)]
    away = [stop(f'a:{i}', 7.0 + i, 45.0, 'l:2') for i in range(5)]
    crossing = stop('n:x', 6.02, 45.0, 'l:2')
    lines = [line('l:1', '1'), line('l:2', '1')]

    found = matched_line(osm_line('1', []), [*stops, *away, crossing], lines)
    assert found == 'l:1'
    assert matched_line(osm_line('1', []), [*away, crossing], lines) is None


# --- the step ---


@pytest.fixture
def step(tmp_path, monkeypatch):
    osm, matched = tmp_path / 'osm', tmp_path / 'matched'
    osm.mkdir()
    match.write(str(osm / 'lines.geojsonl'), [osm_line('1', STOPS)])
    match.write(str(osm / 'stops.geojsonl'), [osm_stop(6.0, 45.0)])
    monkeypatch.setenv('DATABASE_URL', 'unused')

    def run(*options, matching=True):
        stops = [stop(f'n:{i}', *at, 'l:1') for i, at in enumerate(STOPS)]
        lines = [line('l:1', '1' if matching else '2')]
        monkeypatch.setattr(match, 'load', lambda url: (stops, lines, []))
        match.main(str(osm), str(matched), *options)

    run.osm, run.matched = osm, matched
    return run


def ids(path):
    return [f['properties'].get('navitia_id') for f in match.read(str(path))]


def test_the_result_of_the_osm_step_is_kept_to_match_again(step):
    before = (step.osm / 'lines.geojsonl').read_text()
    step()
    step()

    assert (step.osm / 'lines.geojsonl').read_text() == before
    assert ids(step.matched / 'lines.geojsonl') == ['l:1']
    assert json.loads((step.matched / 'report.json').read_text()) == {
        'lines': 100.0,
        'stops': 100.0,
    }


def test_a_sharp_drop_keeps_the_former_result(step, monkeypatch):
    step()
    with pytest.raises(SystemExit):
        step(matching=False)
    assert ids(step.matched / 'lines.geojsonl') == ['l:1']

    monkeypatch.setenv('FORCE', '1')
    step(matching=False)
    assert ids(step.matched / 'lines.geojsonl') == [None]


def test_dry_run_writes_nothing(step, capsys):
    step('--dry-run')

    assert '1 of 1 matched' in capsys.readouterr().out
    assert list(step.matched.iterdir()) == []


def test_without_osm_result_or_navitia_import_the_step_stops(step, monkeypatch):
    monkeypatch.setattr(match, 'load', lambda url: ([], [], []))
    with pytest.raises(SystemExit, match='--map-only'):
        match.main(str(step.osm), str(step.matched))
    with pytest.raises(SystemExit, match='osm step first'):
        match.main(str(step.matched), str(step.matched))
