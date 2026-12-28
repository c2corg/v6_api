import json
from pathlib import Path

from c2corg_api.itinevert.hubs import (
    Hub,
    modes_filter,
    order_hubs,
    rank_hubs,
    select_gates,
    select_hubs,
    supplement_stop_areas,
)

GRENOBLE = '38185'
CENTRE = (5.7245, 45.1885)

# Real answers of Navitia around the centre of a zone (5 km, the exit modes),
# trimmed to the fields of the rule.
FIXTURES = json.loads(
    (Path(__file__).parent / 'fixtures' / 'gates.json').read_text(encoding='utf-8')
)
CENTRES = {
    'paris': (2.3470, 48.8590),
    'lyon': (4.8320, 45.7578),
    'marseille': (5.3740, 43.2950),
    'voiron': (5.5900, 45.3640),
    'grenoble': CENTRE,
}


def _stop_area(id, lon, lat, lines, insee=GRENOBLE):
    return {
        'id': id,
        'name': id,
        'coord': {'lon': str(lon), 'lat': str(lat)},
        'administrative_regions': [{'insee': insee}, {'insee': ''}],
        'lines': [
            {
                'id': f'line:{line}',
                'physical_modes': [{'id': f'physical_mode:{mode}', 'name': mode}],
            }
            for line, mode in lines
        ],
    }


def _lines(prefix, count, mode='Train'):
    return [(f'{prefix}{i}', mode) for i in range(count)]


def _gates(city, supplement=False):
    stop_areas = FIXTURES[city]
    if supplement:
        stop_areas = stop_areas + supplement_stop_areas(FIXTURES[f'{city}_supplement'])
    return select_gates(rank_hubs(stop_areas, CENTRES[city]))


def _names(hubs):
    return [h.name for h in hubs]


def _gate(id, lon, line_ids):
    return Hub(id, id, lon, 45, len(line_ids), line_ids=line_ids)


def test_modes_filter():
    assert modes_filter().startswith(
        'physical_mode.id=physical_mode:Train or physical_mode.id='
    )
    assert modes_filter(('Train',)) == 'physical_mode.id=physical_mode:Train'


def test_rank_hubs_groups_the_stop_areas_of_a_gate():
    stop_areas = [
        # the station and its bus station, 100 m apart, sharing a line
        _stop_area('station', 5.7146, 45.1914, _lines('t', 8) + [('c0', 'Coach')]),
        _stop_area('bus-station', 5.7158, 45.1910, _lines('c', 5, 'Coach')),
        # only buses and a tramway: no gate
        _stop_area('tram', 5.7300, 45.1850, _lines('tram', 3, 'Tramway')),
        _stop_area('bus', 5.7240, 45.1890, _lines('b', 30, 'Bus')),
        # another town: the gates are around the centre, whatever the town
        _stop_area('elsewhere', 5.7200, 45.1900, _lines('x', 2), insee='38179'),
    ]
    hubs = rank_hubs(stop_areas, CENTRE)
    assert [h.stop_area_id for h in hubs] == ['station', 'elsewhere']
    station = hubs[0]
    # a line of the two stop areas counts once
    assert station.lines == 13
    assert station.modes == {'Train': 8, 'Coach': 5}
    assert sorted(station.stop_area_ids) == ['bus-station', 'station']
    assert len(station.line_ids) == 13


def test_rank_hubs_fallback_counts_the_buses_of_the_town():
    stop_areas = [
        _stop_area('bus', 5.7240, 45.1890, _lines('b', 3, 'Bus')),
        _stop_area('elsewhere', 5.7200, 45.1900, _lines('x', 30, 'Bus'), insee='38179'),
    ]
    hubs = rank_hubs(stop_areas, CENTRE, GRENOBLE, modes=None)
    assert [(h.stop_area_id, h.lines) for h in hubs] == [('bus', 3)]


def test_rank_hubs_tie_closest_to_the_centre():
    stop_areas = [
        _stop_area('far', 5.70, 45.17, _lines('a', 2, 'Coach')),
        _stop_area('close', 5.7246, 45.1886, _lines('b', 2, 'Coach')),
    ]
    assert [h.stop_area_id for h in rank_hubs(stop_areas, CENTRE)] == [
        'close',
        'far',
    ]


def test_rank_hubs_named_after_its_station():
    stop_areas = [
        _stop_area('Gare Routiere Sud', 5.5900, 45.3640, _lines('c', 4, 'Coach')),
        _stop_area('Voiron', 5.5905, 45.3641, _lines('t', 3)),
    ]
    (hub,) = rank_hubs(stop_areas, CENTRES['voiron'])
    # the bus station has more lines, the station gives its name
    assert (hub.name, hub.lines) == ('Voiron', 7)


def test_select_gates_thresholds():
    # 40 lines: at least 4 of them (a tenth)
    hubs = [
        _gate('a', 5.00, [f'a{i}' for i in range(40)]),
        _gate('b', 5.03, [f'b{i}' for i in range(4)]),
        _gate('c', 5.06, [f'c{i}' for i in range(3)]),
    ]
    assert _names(select_gates(hubs)) == ['a', 'b']
    # configurable
    assert _names(select_gates(hubs, relative=0, min_lines=1)) == ['a', 'b', 'c']
    assert _names(select_gates(hubs, relative=0, max_gates=2)) == ['a', 'b']
    # at least two lines
    assert select_gates([_gate('a', 5.0, ['a'])]) == []
    assert select_gates([]) == []


def test_select_gates_overlap_and_nearby_groups():
    best = _gate('best', 5.000, [f'l{i}' for i in range(10)])
    # 500 m away with its own lines: a gate
    close = _gate('close', 5.007, [f'x{i}' for i in range(9)])
    # 500 m away, 6 lines of its 10 already served: a duplicate
    near_twin = _gate('near-twin', 5.008, [f'l{i}' for i in range(6)] + list('abcd'))
    # 500 m away, 4 lines of its 10 already served: its lines are new enough
    near_other = _gate(
        'near-other', 5.006, [f'l{i}' for i in range(4)] + list('efghij')
    )
    # 2 km away, all its lines already served
    twin = _gate('twin', 5.030, [f'l{i}' for i in range(10)])
    # 2.5 km away, 8 lines of 10 served: far, so a gate of its own
    other = _gate('other', 5.040, [f'l{i}' for i in range(8)] + ['a', 'b'])
    # 2.5 km away, 9 lines of 10 served: a duplicate even far away
    far_twin = _gate('far-twin', 5.045, [f'l{i}' for i in range(9)] + ['z'])
    hubs = [best, close, near_twin, near_other, twin, other, far_twin]
    assert _names(select_gates(hubs)) == ['best', 'close', 'near-other', 'other']
    # configurable
    assert 'near-twin' in _names(select_gates(hubs, near_overlap=0.7))
    assert 'far-twin' in _names(select_gates(hubs, overlap=1.1))


def test_select_gates_paris_with_the_long_distance_lines():
    # the regional coverage has the RER and the Transilien only
    assert max(h.lines for h in _gates('paris')) < 10
    gates = _gates('paris', supplement=True)
    assert _names(gates) == [
        'Gare de Lyon',
        'Gare Montparnasse',
        "Gare d'Austerlitz",
        'Gare du Nord',
        "Gare de l'Est",
        'Gare Saint-Lazare',
    ]
    lyon = gates[0]
    assert lyon.lines == 39
    assert lyon.modes['Train'] == 34
    # placed and identified by the stop area of the regional coverage
    assert lyon.stop_area_id == 'stop_area:IDFM:73626'
    assert 'stop_area:SNC:StopArea:OCE87686006' in lyon.stop_area_ids


def test_supplement_stop_areas_keeps_the_national_lines_only():
    stop_areas = FIXTURES['paris_supplement'] + [
        _stop_area('stop_area:TRN:IDFM:1', 2.3, 48.8, _lines('r', 2))
    ]
    found = supplement_stop_areas(stop_areas)
    assert found
    assert all(s['id'].startswith('stop_area:SNC:') and s['supplement'] for s in found)
    # the RER and Transilien lines of the stop areas of the national operator
    # are the ones of the regional coverage already
    assert {line['network']['name'] for s in found for line in s['lines']} == {'SNCF'}


def test_select_gates_lyon():
    gates = _gates('lyon')
    # the bus station beside Part-Dieu serves its lines
    assert _names(gates) == ['Lyon Part Dieu', 'Lyon Perrache', 'Grange Blanche']
    assert [h.lines for h in gates][:2] == [47, 37]


def test_select_gates_grenoble_without_the_duplicate_coach_stops():
    hubs = rank_hubs(FIXTURES['grenoble'], CENTRES['grenoble'])
    # the stops of a coach network all over the town
    assert {'Durand Savoyat', 'Oxford'} <= set(_names(hubs))
    gates = select_gates(hubs)
    assert _names(gates) == ['Grenoble']
    assert gates[0].lines == 29
    assert gates[0].modes == {'Coach': 16, 'Train': 13}
    # they would be gates without the rule of the lines already served
    assert len(select_gates(hubs, overlap=1.1)) > 1


def test_select_gates_voiron_is_named_after_its_station():
    gates = _gates('voiron')
    assert _names(gates) == ['Moirans', 'Voiron']
    voiron = gates[1]
    assert voiron.modes == {'Coach': 4, 'Train': 3}
    # it groups the station and the bus stations
    assert len(voiron.stop_area_ids) == 3


def test_select_gates_marseille():
    assert _names(_gates('marseille')) == [
        'Marseille Saint-Charles',
        'Marseille Blancarde',
    ]


def _hub(id, lines, lon=0.0, lat=0.0):
    return Hub(id, id, lon, lat, lines)


def test_select_hubs_more_than_10_lines():
    hubs = [_hub('a', 52), _hub('b', 13), _hub('c', 11), _hub('d', 10)]
    assert [h.stop_area_id for h in select_hubs(hubs)] == ['a', 'b', 'c']


def test_select_hubs_at_most():
    hubs = [_hub(str(i), 50 - i) for i in range(10)]
    assert len(select_hubs(hubs)) == 6


def test_select_hubs_small_town_keeps_the_best():
    assert [h.stop_area_id for h in select_hubs([_hub('a', 2), _hub('b', 1)])] == ['a']
    assert select_hubs([]) == []


# a station and a smaller one 4 km to the north-west
STATION = ('station', 29, 5.7146, 45.1914)
SMALL = ('small', 24, 5.6850, 45.2250)


def _order(address, cached=None):
    hubs = [_hub(*STATION), _hub(*SMALL)]
    return [(h.stop_area_id, round(d)) for h, d in order_hubs(hubs, *address, cached)]


def test_order_hubs_by_lines_and_distance():
    # in the big town: 29 lines at 0.8 km against 24 at 5.1 km
    assert _order((5.7245, 45.1885))[0] == ('station', 840)
    # next to the small one
    assert _order((5.6860, 45.2255))[0][0] == 'small'
    # the distance to the address is returned for each
    assert dict(_order((5.6860, 45.2255)))['small'] < 100


def test_order_hubs_prefers_a_gate_already_searched():
    near_small = (5.6860, 45.2255)
    assert _order(near_small)[0][0] == 'small'
    # nothing cached, the best one cached, or one too far behind
    assert _order(near_small, {})[0][0] == 'small'
    assert _order(near_small, {'small': True})[0][0] == 'small'
    assert _order(near_small, {'station': True})[0][0] == 'small'
    # in between, both within 20% of the best score
    between = (5.6990, 45.2080)
    best, other = [i for i, _ in _order(between)]
    assert _order(between, {other: True})[0][0] == other
