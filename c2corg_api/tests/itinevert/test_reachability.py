from datetime import date

from c2corg_api.itinevert.reachability import (
    OUTBOUND,
    RETURN,
    Access,
    StopAreaLink,
    StopTime,
    StopTimeIndex,
    compact,
    fits,
    minutes_from,
    route_access,
    stop_times,
    uncompact,
    walking_minutes,
    waypoint_access,
)

DAY = date(2026, 12, 5)

# two stops of the Vercors, 1 km apart
VILLARD = (5.5530, 45.0717)
LANS = (5.5895, 45.1280)


def _journey(place_key, stop_id, lon, lat, moment):
    key = 'arrival_date_time' if place_key == 'to' else 'departure_date_time'
    return {
        place_key: {
            'id': stop_id,
            'stop_point': {'id': stop_id, 'coord': {'lon': str(lon), 'lat': str(lat)}},
        },
        key: moment,
    }


def test_minutes_from():
    assert minutes_from(DAY, '20261205T082700') == 8 * 60 + 27
    # after midnight
    assert minutes_from(DAY, '20261206T001000') == 1440 + 10


def test_stop_times_outbound_keeps_the_earliest_arrival():
    answer = {
        'journeys': [
            _journey('to', 'sp:1', *VILLARD, '20261205T090000'),
            _journey('to', 'sp:1', *VILLARD, '20261205T082700'),
            _journey('to', 'sp:2', *LANS, '20261205T081700'),
            # an address, not a stop point
            {
                'to': {'id': 'addr', 'address': {}},
                'arrival_date_time': '20261205T070000',
            },
        ]
    }
    journeys = iter(answer['journeys'])
    times = {t.stop_point_id: t.minutes for t in stop_times(journeys, OUTBOUND, DAY)}
    assert times == {'sp:1': 507, 'sp:2': 497}


def test_stop_times_return_keeps_the_latest_departure():
    answer = {
        'journeys': [
            _journey('from', 'sp:1', *VILLARD, '20261205T175500'),
            _journey('from', 'sp:1', *VILLARD, '20261205T163000'),
        ]
    }
    (t,) = stop_times(iter(answer['journeys']), RETURN, DAY)
    assert t.minutes == 17 * 60 + 55


def test_compact_round_trip():
    times = [StopTime('sp:1', 5.553, 45.0717, 507)]
    assert uncompact(compact(times)) == times


def test_index_finds_the_stop_points_around():
    index = StopTimeIndex(
        [StopTime('sp:1', *VILLARD, 507), StopTime('sp:2', 5.5531, 45.0718, 520)],
        OUTBOUND,
    )
    assert index.best_around(*VILLARD) == 507
    # 1 km away: none
    assert index.best_around(5.5530, 45.0807) is None


def test_index_return_takes_the_latest():
    index = StopTimeIndex(
        [StopTime('sp:1', *VILLARD, 1000), StopTime('sp:2', 5.5531, 45.0718, 1075)],
        RETURN,
    )
    assert index.best_around(*VILLARD) == 1075


def test_walking_minutes():
    # 1.12 m/s: 1 km in 15 minutes
    assert walking_minutes(1.0) == 15
    assert walking_minutes(0) == 0


def test_waypoint_access_adds_the_walk():
    outbound = StopTimeIndex([StopTime('sp:1', *VILLARD, 507)], OUTBOUND)
    back = StopTimeIndex([StopTime('sp:1', *VILLARD, 1075)], RETURN)
    links = [StopAreaLink(10, *VILLARD, 1.0), StopAreaLink(11, *LANS, 0.1)]
    access = waypoint_access(links, outbound, back)
    assert access[10] == Access(507 + 15, 1075 - 15)
    assert access[10].time_on_site == 1075 - 507 - 30
    # its stop is not served
    assert access[11] == Access(None, None)
    assert access[11].time_on_site is None


def test_waypoint_access_best_stop_each_way():
    # arrival by one stop area, departure from another one
    outbound = StopTimeIndex([StopTime('sp:1', *VILLARD, 500)], OUTBOUND)
    back = StopTimeIndex([StopTime('sp:2', *LANS, 1100)], RETURN)
    links = [StopAreaLink(10, *VILLARD, 0), StopAreaLink(10, *LANS, 0)]
    assert waypoint_access(links, outbound, back)[10] == Access(500, 1100)


def test_route_access_not_traverse_stays_at_one_waypoint():
    waypoints = {1: Access(500, 600), 2: Access(700, 1100), 3: Access(450, None)}
    access = route_access([1, 2, 3], waypoints, traverse=False)
    assert (access.arrival, access.departure) == (700, 1100)
    assert access.arrival_waypoint_id == access.departure_waypoint_id == 2
    assert access.time_on_site == 400


def test_route_access_traverse_changes_waypoint():
    waypoints = {1: Access(450, None), 2: Access(700, 1100)}
    access = route_access([1, 2], waypoints, traverse=True)
    assert (access.arrival_waypoint_id, access.departure_waypoint_id) == (1, 2)
    assert access.time_on_site == 650


def test_route_access_unreached():
    access = route_access([1, 4], {1: Access(None, 900)}, traverse=False)
    assert access.time_on_site is None
    assert route_access([1], {1: Access(900, 800)}, traverse=True).time_on_site is None


def test_fits():
    access = route_access([1], {1: Access(500, 1000)}, traverse=False)
    assert fits(access, 400) is True
    assert fits(access, 600) is False
    # duration unknown: the time on site is shown
    assert fits(access, None) is None
    assert fits(route_access([9], {}, traverse=False), 60) is False
