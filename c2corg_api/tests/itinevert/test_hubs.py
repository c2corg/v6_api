from c2corg_api.itinevert.hubs import (
    Hub,
    hub_modes_filter,
    rank_hubs,
    select_hubs,
)

GRENOBLE = '38185'
CENTRE = (5.7245, 45.1885)


def _stop_area(id, lon, lat, lines, insee=GRENOBLE):
    return {
        'id': id,
        'name': id,
        'coord': {'lon': str(lon), 'lat': str(lat)},
        'administrative_regions': [{'insee': insee}, {'insee': ''}],
        'lines': [
            {'id': f'line:{line}', 'physical_modes': [{'name': mode}]}
            for line, mode in lines
        ],
    }


def _lines(prefix, count, mode='Bus'):
    return [(f'{prefix}{i}', mode) for i in range(count)]


def test_hub_modes_filter():
    assert hub_modes_filter().startswith(
        'physical_mode.id=physical_mode:Train or physical_mode.id='
    )


def test_rank_hubs_groups_the_stop_areas_of_a_hub():
    stop_areas = [
        # the station and its bus station, 100 m apart, sharing a line
        _stop_area(
            'station', 5.7146, 45.1914, _lines('t', 8, 'Train') + [('c0', 'Coach')]
        ),
        _stop_area('bus-station', 5.7158, 45.1910, _lines('c', 5, 'Coach')),
        _stop_area('tram', 5.7300, 45.1850, _lines('tram', 3, 'Tramway')),
        # another town
        _stop_area('elsewhere', 5.7200, 45.1900, _lines('x', 30), insee='38179'),
    ]
    hubs = rank_hubs(stop_areas, GRENOBLE, CENTRE)
    assert [h.stop_area_id for h in hubs] == ['station', 'tram']
    station = hubs[0]
    assert station.lines == 13
    assert station.modes == {'Train': 8, 'Coach': 5}
    assert sorted(station.stop_area_ids) == ['bus-station', 'station']


def test_rank_hubs_tie_closest_to_the_centre():
    stop_areas = [
        _stop_area('far', 5.70, 45.17, _lines('a', 2, 'Coach')),
        _stop_area('close', 5.7246, 45.1886, _lines('b', 2, 'Coach')),
    ]
    assert [h.stop_area_id for h in rank_hubs(stop_areas, GRENOBLE, CENTRE)] == [
        'close',
        'far',
    ]


def _hub(id, lines):
    return Hub(id, id, 0, 0, lines)


def test_select_hubs_more_than_10_lines():
    hubs = [_hub('a', 52), _hub('b', 13), _hub('c', 11), _hub('d', 10)]
    assert [h.stop_area_id for h in select_hubs(hubs)] == ['a', 'b', 'c']


def test_select_hubs_at_most():
    hubs = [_hub(str(i), 50 - i) for i in range(10)]
    assert len(select_hubs(hubs)) == 6


def test_select_hubs_small_town_keeps_the_best():
    assert [h.stop_area_id for h in select_hubs([_hub('a', 2), _hub('b', 1)])] == ['a']
    assert select_hubs([]) == []
