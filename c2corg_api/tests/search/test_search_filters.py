import pytest
from elasticsearch.dsl.query import (
    Bool,
    Exists,
    GeoBoundingBox,
    Range,
    Script,
    Term,
    Terms,
)

from c2corg_api.search import (
    SCORE_SORT,
    create_search,
    get_text_query,
    search_filters,
    search_preference,
)
from c2corg_api.search.mappings.image_mapping import SearchImage
from c2corg_api.search.mappings.outing_mapping import SearchOuting
from c2corg_api.search.mappings.route_mapping import SearchRoute
from c2corg_api.search.mappings.waypoint_mapping import SearchWaypoint
from c2corg_api.search.search_filters import (
    PERIOD_SCRIPT,
    build_query,
    create_bbox_filter,
    create_filter,
    get_sort_keys,
    sortable_fields,
)


def test_build_query():
    params = {'q': 'search word', 'walt': '1500', 'a': '1234,4567', 'l': 'fr'}
    meta_params = {'limit': 10, 'offset': 0}
    query = build_query(params, meta_params, 'w')
    expected_query = (
        create_search('w')
        .query(get_text_query('search word', 'w'))
        .sort(*SCORE_SORT)
        .filter(Term(available_locales='fr'))
        .filter(Terms(areas=[1234, 4567]))
        .filter(Range(elevation={'gte': 1500}))
        .source(False)
        .extra(from_=0, size=10, track_total_hits=True)
    )
    assert_query_equal(query, expected_query)


def test_build_query_preference():
    """Send every page of a full-text search to the same shard copies."""
    meta_params = {'limit': 10, 'offset': 0}
    page1 = build_query({'q': 'dry-tooling'}, meta_params, 'w')
    page2 = build_query({'q': 'dry-tooling'}, {'limit': 10, 'offset': 10}, 'w')
    other = build_query({'q': 'mont blanc'}, meta_params, 'w')
    no_term = build_query({'walt': '1500'}, meta_params, 'w')

    assert page1._params['preference'] == search_preference('dry-tooling')
    assert page1._params['preference'] == page2._params['preference']
    assert other._params['preference'] != page1._params['preference']
    assert not page1._params['preference'].startswith('_')
    assert 'preference' not in no_term._params


def test_build_query_bbox():
    params = {
        'q': 'search word',
        'walt': '1500',
        'bbox': '699398,5785365,699498,5785465',
    }
    meta_params = {'limit': 10, 'offset': 0}
    query = build_query(params, meta_params, 'w')
    expected_query = (
        create_search('w')
        .query(get_text_query('search word', 'w'))
        .sort(*SCORE_SORT)
        .filter(Range(elevation={'gte': 1500}))
        .filter(
            GeoBoundingBox(
                geom={
                    'left': 6.28279913,
                    'bottom': 46.03129072,
                    'right': 6.28369744,
                    'top': 46.03191439,
                },
            )
        )
        .source(False)
        .extra(from_=0, size=10, track_total_hits=True)
    )
    assert_query_equal(query, expected_query)


def test_build_query_limit_offset():
    params = {'q': 'search word'}
    meta_params = {'limit': 20, 'offset': 40}
    query = build_query(params, meta_params, 'w')
    expected_query = (
        create_search('w')
        .query(get_text_query('search word', 'w'))
        .sort(*SCORE_SORT)
        .source(False)
        .extra(from_=40, size=20, track_total_hits=True)
    )
    assert_query_equal(query, expected_query)


def test_build_query_sort_outing():
    params = {'act': 'skitouring'}
    meta_params = {'limit': 20, 'offset': 40}
    query = build_query(params, meta_params, 'o')
    expected_query = (
        create_search('o')
        .filter(Term(activities='skitouring'))
        .source(False)
        .sort({'date_end': {'order': 'desc'}}, {'id': {'order': 'desc'}})
        .extra(from_=40, size=20, track_total_hits=True)
    )
    assert_query_equal(query, expected_query)


def test_build_query_sort_keys():
    params = {'sort': '-elevation_max,height_diff_up'}
    query = build_query(params, {'limit': 20, 'offset': 0}, 'r')
    assert query.to_dict()['sort'] == [
        {'elevation_max': {'order': 'desc'}},
        'height_diff_up',
    ]


@pytest.mark.parametrize(
    ('sort', 'keys'),
    [
        # text fields, unknown fields, scripts: ignored
        ('title_fr,description_fr', []),
        ('nothing,-global_rating', ['-global_rating']),
        ('_script,--id,-id', ['-id']),
        # each field once, whatever its order
        ('id,id,-id', ['id']),
        (
            'elevation_max,-elevation_min,height_diff_up,elevation_max',
            ['elevation_max', '-elevation_min', 'height_diff_up'],
        ),
        ('', []),
        (None, []),
    ],
)
def test_get_sort_keys(sort, keys):
    assert get_sort_keys(sort, 'r') == keys


def test_ignored_sort_keys_give_the_default_sort():
    query = build_query({'sort': 'description_fr'}, {'limit': 20, 'offset': 0}, 'r')
    assert query.to_dict()['sort'] == [{'id': {'order': 'desc'}}]


def test_sortable_fields():
    # the fields the UI sorts by (sortable fields of c2c_ui)
    assert {'id', 'elevation_max', 'global_rating', 'route_length'} <= (
        sortable_fields('r')
    )
    assert {'date_end', 'condition_rating', 'elevation_access'} <= (
        sortable_fields('o')
    )
    assert 'title_fr' not in sortable_fields('r')


def assert_query_equal(query1, query2):
    q1 = query1.to_dict()
    q2 = query2.to_dict()

    assert q1.get('_source') == q2.get('_source')
    assert q1.get('track_total_hits') == q2.get('track_total_hits')
    assert q1['from'] == q2['from']
    assert q1['size'] == q2['size']
    assert q1.get('sort') == q2.get('sort')

    if 'bool' in q1['query'] or 'bool' in q2['query']:
        bool1 = q1['query']['bool']
        bool2 = q2['query']['bool']
        if 'must' in bool1 or 'must' in bool2:
            assert bool1['must'] == bool2['must']
        if 'should' in bool1 or 'should' in bool2:
            assert bool1['should'] == bool2['should']
        if 'filter' in bool1 or 'filter' in bool2:
            filters1 = bool1['filter']
            filters2 = bool2['filter']
            assert_filters_equal(filters1, filters2)
    else:
        assert q1['query'] == q2['query']


def assert_filters_equal(filters1, filters2):
    assert len(filters1) == len(filters2)

    normal_filters1 = set(str(f) for f in filters1 if 'geo_bounding_box' not in f)
    normal_filters2 = set(str(f) for f in filters2 if 'geo_bounding_box' not in f)
    assert normal_filters1 == normal_filters2

    bbox_filters1 = [f for f in filters1 if 'geo_bounding_box' in f]
    bbox_filters2 = [f for f in filters2 if 'geo_bounding_box' in f]

    if bbox_filters1 or bbox_filters2:
        assert_bbox_filter_equal(bbox_filters1[0], bbox_filters2[0])


def test_create_filter_range():
    assert create_filter('not a valid field', '1500,2500', SearchWaypoint) is None
    assert create_filter('walt', '', SearchWaypoint) is None
    assert create_filter('walt', 'not a, number', SearchWaypoint) is None
    assert create_filter('walt', '1500,2500', SearchWaypoint) == Range(
        elevation={'gte': 1500, 'lte': 2500}
    )
    assert create_filter('walt', '1500.5,2500.99', SearchWaypoint) == Range(
        elevation={'gte': 1500.5, 'lte': 2500.99}
    )
    assert create_filter('walt', '1500,', SearchWaypoint) == Range(
        elevation={'gte': 1500}
    )
    assert create_filter('walt', '1500', SearchWaypoint) == Range(
        elevation={'gte': 1500}
    )
    assert create_filter('walt', ',2500', SearchWaypoint) == Range(
        elevation={'lte': 2500}
    )
    assert create_filter('walt', 'NaN,2500', SearchWaypoint) == Range(
        elevation={'lte': 2500}
    )
    assert create_filter('walt', '1500,NaN', SearchWaypoint) == Range(
        elevation={'gte': 1500}
    )


def test_create_filter_enum_range():
    assert create_filter('not a valid field', 'medium,great', SearchWaypoint) is None
    assert create_filter('qa', '', SearchWaypoint) is None
    assert create_filter('qa', 'not a, valid enum', SearchWaypoint) is None
    assert create_filter('qa', 'medium,great', SearchWaypoint) == Range(
        quality={'gte': 2, 'lte': 4}
    )
    assert create_filter('qa', 'medium,', SearchWaypoint) == Range(quality={'gte': 2})
    assert create_filter('qa', 'medium', SearchWaypoint) == Range(quality={'gte': 2})
    assert create_filter('qa', ',great', SearchWaypoint) == Range(quality={'lte': 4})
    assert create_filter('qa', 'invalid enum,great', SearchWaypoint) == Range(
        quality={'lte': 4}
    )
    assert create_filter('qa', 'medium,invalid enum', SearchWaypoint) == Range(
        quality={'gte': 2}
    )


def test_create_filter_enum_range_min_max():
    assert create_filter('not a valid field', '4b,6c', SearchWaypoint) is None
    assert create_filter('crat', '', SearchWaypoint) is None
    assert create_filter('crat', 'invalid term', SearchWaypoint) is None
    assert create_filter('crat', '4b', SearchWaypoint) is None
    assert create_filter('crat', '4b,invalid term', SearchWaypoint) is None
    assert create_filter('crat', 'invalid term,6c', SearchWaypoint) is None
    assert create_filter('crat', '4b,6c', SearchWaypoint) == Bool(
        must_not=Bool(
            should=[
                Range(climbing_rating_min={'gt': 17}),
                Range(climbing_rating_max={'lt': 5}),
                Bool(
                    must_not=[
                        Exists(field='climbing_rating_min'),
                        Exists(field='climbing_rating_max'),
                    ]
                ),
            ]
        )
    )


def test_create_filter_integer_range():
    assert create_filter('not a valid field', '1200,2400', SearchRoute) is None
    assert create_filter('ele', '', SearchRoute) is None
    assert create_filter('ele', 'invalid term', SearchRoute) is None
    assert create_filter('ele', '1200', SearchRoute) is None
    assert create_filter('ele', '1200,invalid term', SearchRoute) is None
    assert create_filter('ele', 'invalid term,2400', SearchRoute) is None
    assert create_filter('ele', '1200,2400', SearchRoute) == Bool(
        must_not=Bool(
            should=[
                Range(elevation_min={'gt': 2400}),
                Range(elevation_max={'lt': 1200}),
                Bool(
                    must_not=[
                        Exists(field='elevation_min'),
                        Exists(field='elevation_max'),
                    ]
                ),
            ]
        )
    )
    assert create_filter('height', '1200,2400', SearchWaypoint) == Bool(
        must_not=Bool(
            should=[
                Range(height_min={'gt': 2400}),
                Range(height_max={'lt': 1200}),
                Bool(
                    must_not=[
                        Exists(field='height_min'),
                        Exists(field='height_max'),
                    ]
                ),
            ]
        )
    )


def test_create_filter_enum():
    assert create_filter('wtyp', '', SearchWaypoint) is None
    assert create_filter('wtyp', 'invalid type', SearchWaypoint) is None
    assert create_filter('wtyp', 'summit', SearchWaypoint) == Term(
        waypoint_type='summit'
    )
    assert create_filter('wtyp', 'summit,invalid type', SearchWaypoint) == Term(
        waypoint_type='summit'
    )
    assert create_filter('wtyp', 'summit,lake', SearchWaypoint) == Terms(
        waypoint_type=['summit', 'lake']
    )


def test_create_filter_arrayenum():
    assert create_filter('wrock', '', SearchWaypoint) is None
    assert create_filter('wrock', 'invalid type', SearchWaypoint) is None
    assert create_filter('wrock', 'basalte', SearchWaypoint) == Term(
        rock_types='basalte'
    )
    assert create_filter('wrock', 'basalte,invalid type', SearchWaypoint) == Term(
        rock_types='basalte'
    )
    assert create_filter('wrock', 'basalte,calcaire', SearchWaypoint) == Terms(
        rock_types=['basalte', 'calcaire']
    )


def test_create_filter_available_locales():
    assert create_filter('l', '', SearchWaypoint) is None
    assert create_filter('l', 'invalid type', SearchWaypoint) is None
    assert create_filter('l', 'en', SearchWaypoint) == Term(available_locales='en')
    assert create_filter('l', 'en,invalid type', SearchWaypoint) == Term(
        available_locales='en'
    )
    assert create_filter('l', 'en,fr', SearchWaypoint) == Terms(
        available_locales=['en', 'fr']
    )


def test_create_filter_bool():
    assert create_filter('plift', '', SearchWaypoint) is None
    assert create_filter('plift', 'invalid value', SearchWaypoint) is None
    assert create_filter('plift', 'true', SearchWaypoint) == Term(lift_access=True)
    assert create_filter('plift', 'True', SearchWaypoint) == Term(lift_access=True)
    assert create_filter('plift', '1', SearchWaypoint) == Term(lift_access=True)
    assert create_filter('plift', 'false', SearchWaypoint) == Term(lift_access=False)
    assert create_filter('plift', 'False', SearchWaypoint) == Term(lift_access=False)
    assert create_filter('plift', '0', SearchWaypoint) == Term(lift_access=False)


def test_create_filter_has_track():
    for search_model in (SearchOuting, SearchRoute):
        assert create_filter('trk', 'true', search_model) == Term(has_track=True)
        assert create_filter('trk', '0', search_model) == Term(has_track=False)
        assert create_filter('trk', 'invalid value', search_model) is None
    # the other documents have no such filter
    assert create_filter('trk', 'true', SearchWaypoint) is None


@pytest.mark.parametrize('value', ['true', '1'])
@pytest.mark.parametrize(
    ('doc_type', 'field', 'ids_function'),
    [
        ('r', 'waypoints', 'get_served_access_waypoint_ids'),
        ('w', 'id', 'get_served_waypoint_ids'),
    ],
)
def test_build_query_public_transport(
    monkeypatch, doc_type, field, ids_function, value
):
    """`rtp` keeps the routes and waypoints with an access near a stop."""
    monkeypatch.setattr(search_filters, ids_function, lambda: [12, 34])
    meta_params = {'limit': 10, 'offset': 0}
    query = build_query({'rtp': value}, meta_params, doc_type)
    assert {'terms': {field: [12, 34]}} in query.to_dict()['query']['bool']['filter']


def test_build_query_public_transport_off(monkeypatch):
    """No filter when `rtp` is not true, nor for the other documents."""

    def fail():
        raise AssertionError('the stops are not read')

    monkeypatch.setattr(search_filters, 'get_served_access_waypoint_ids', fail)
    monkeypatch.setattr(search_filters, 'get_served_waypoint_ids', fail)
    meta_params = {'limit': 10, 'offset': 0}
    for params, doc_type in (
        ({'rtp': 'false'}, 'r'),
        ({'rtp': ''}, 'r'),
        ({'rtp': 'false'}, 'w'),
        ({'rtp': 'true'}, 'o'),
    ):
        assert 'query' not in build_query(params, meta_params, doc_type).to_dict()


def test_create_filter_outing_days():
    # the trips: two days at least
    assert create_filter('odays', '2', SearchOuting) == Range(days={'gte': 2})
    assert create_filter('odays', '2,3', SearchOuting) == Range(
        days={'gte': 2, 'lte': 3}
    )
    assert create_filter('odays', 'many', SearchOuting) is None
    assert create_filter('odays', '2', SearchRoute) is None


def test_create_filter_area_ids():
    assert create_filter('a', '', SearchWaypoint) is None
    assert create_filter('a', 'invalid id', SearchWaypoint) is None
    assert create_filter('a', '123', SearchWaypoint) == Term(areas=123)
    assert create_filter('a', '123,invalid id', SearchWaypoint) == Term(areas=123)
    assert create_filter('a', '123,456', SearchWaypoint) == Terms(areas=[123, 456])


def test_create_filter_date_range():
    assert create_filter('date', '', SearchOuting) is None
    assert create_filter('date', 'invalid date', SearchOuting) is None
    assert create_filter('date', '2016-01-01', SearchOuting) == Bool(
        must=[
            Range(date_start={'lte': '2016-01-01'}),
            Range(date_end={'gte': '2016-01-01'}),
        ]
    )
    assert create_filter('date', '2016-01-01,invalid date', SearchOuting) == Bool(
        must=[
            Range(date_start={'lte': '2016-01-01'}),
            Range(date_end={'gte': '2016-01-01'}),
        ]
    )
    assert create_filter('date', '2016-01-01,2016-01-01', SearchOuting) == Bool(
        must=[
            Range(date_start={'lte': '2016-01-01'}),
            Range(date_end={'gte': '2016-01-01'}),
        ]
    )
    assert create_filter('date', '2016-01-01,2016-01-03', SearchOuting) == Bool(
        must_not=Bool(
            should=[
                Range(date_start={'gt': '2016-01-03'}),
                Range(date_end={'lt': '2016-01-01'}),
            ]
        )
    )


def test_create_filter_open_date_range():
    # from a date on: the outings which end on or after it
    assert create_filter('date', '2016-01-01,', SearchOuting) == Range(
        date_end={'gte': '2016-01-01'}
    )
    # up to a date: the outings which start on or before it
    assert create_filter('date', ',2016-01-03', SearchOuting) == Range(
        date_start={'lte': '2016-01-03'}
    )
    assert create_filter('date', ',', SearchOuting) is None
    assert create_filter('date', ',invalid date', SearchOuting) is None
    assert create_filter('date', 'invalid date,', SearchOuting) is None


def test_create_filter_period():
    assert create_filter('period', '', SearchOuting) is None
    assert create_filter('period', 'invalid date', SearchOuting) is None
    assert create_filter('period', '10-01', SearchOuting) is None
    assert create_filter('period', '10-01,09-02', SearchOuting) is None
    assert create_filter('period', '2016-10-01', SearchOuting) is None
    assert create_filter('period', '2016-10-01, 12-31', SearchOuting) is None
    assert create_filter('period', '12-31, 2016-10-01', SearchOuting) is None

    script_expected_string = PERIOD_SCRIPT.format(start='date_start', end='date_end')

    assert create_filter('period', '2016-01-02,2019-01-02', SearchOuting) == Script(
        script={
            'source': script_expected_string,
            'lang': 'painless',
            'params': {'min': 1, 'max': 1},
        }
    )
    assert create_filter('period', '2017-10-04,2016-10-10', SearchOuting) == Script(
        script={
            'source': script_expected_string,
            'lang': 'painless',
            'params': {'min': 276, 'max': 282},
        }
    )


def test_create_filter_open_period():
    script_expected_string = PERIOD_SCRIPT.format(start='date_start', end='date_end')

    # from a day to the end of the year
    assert create_filter('period', '2016-01-02,', SearchOuting) == Script(
        script={
            'source': script_expected_string,
            'lang': 'painless',
            'params': {'min': 1, 'max': 364},
        }
    )
    # from the start of the year to a day
    assert create_filter('period', ',2019-01-02', SearchOuting) == Script(
        script={
            'source': script_expected_string,
            'lang': 'painless',
            'params': {'min': 0, 'max': 1},
        }
    )
    assert create_filter('period', ',', SearchOuting) is None
    assert create_filter('period', ',invalid date', SearchOuting) is None
    # from January 1st: the whole year, whatever the year given
    assert create_filter('period', '2016-01-01,', SearchOuting) == Script(
        script={
            'source': script_expected_string,
            'lang': 'painless',
            'params': {'min': 0, 'max': 364},
        }
    )
    # not in the calendar
    assert create_filter('period', '2026-02-30,', SearchOuting) is None
    assert create_filter('period', '2026-02-30,2026-03-01', SearchOuting) is None


def test_create_filter_period_day_of_year():
    script_expected_string = PERIOD_SCRIPT.format(start='date_start', end='date_end')

    # the same days whatever the year, a leap year included
    for year in ('2016', '2025', '2026'):
        assert create_filter(
            'period', f'{year}-03-01,{year}-03-31', SearchOuting
        ) == Script(
            script={
                'source': script_expected_string,
                'lang': 'painless',
                'params': {'min': 59, 'max': 89},
            }
        )
    # over the new year: its end before its start in the year
    assert create_filter('period', '2016-12-15,2017-02-15', SearchOuting) == Script(
        script={
            'source': script_expected_string,
            'lang': 'painless',
            'params': {'min': 348, 'max': 45},
        }
    )
    # February 29th is the 28th
    assert create_filter('period', '2016-02-29,2016-02-29', SearchOuting) == Script(
        script={
            'source': script_expected_string,
            'lang': 'painless',
            'params': {'min': 58, 'max': 58},
        }
    )


def test_create_filter_date():
    assert create_filter('idate', '', SearchImage) is None
    assert create_filter('idate', 'invalid date', SearchImage) is None
    assert create_filter('idate', '2016-01-01', SearchImage) == Range(
        date_time={'gte': '2016-01-01', 'lte': '2016-01-01'}
    )
    assert create_filter('idate', '2016-01-01,invalid date', SearchImage) == Range(
        date_time={'gte': '2016-01-01', 'lte': '2016-01-01'}
    )
    assert create_filter('idate', '2016-01-01,2016-01-01', SearchImage) == Range(
        date_time={'gte': '2016-01-01', 'lte': '2016-01-01'}
    )
    assert create_filter('idate', '2016-01-01,2016-01-03', SearchImage) == Range(
        date_time={'gte': '2016-01-01', 'lte': '2016-01-03'}
    )
    assert create_filter('idate', '2016-01-01,', SearchImage) == Range(
        date_time={'gte': '2016-01-01'}
    )
    assert create_filter('idate', ',2016-01-03', SearchImage) == Range(
        date_time={'lte': '2016-01-03'}
    )


def test_create_bbox_filter_with_a_zero_coordinate():
    # the Greenwich meridian is x = 0, the equator y = 0: they are not missing
    assert create_bbox_filter('0,5000000,100000,5100000') is not None
    assert create_bbox_filter('-100000,0,100000,100000') is not None
    assert create_bbox_filter('0,0,100000,100000') is not None
    # a missing or invalid one still is
    assert create_bbox_filter('0,5000000,100000') is None
    assert create_bbox_filter('0,5000000,100000,abc') is None


def test_create_bbox_filter():
    assert create_bbox_filter('') is None
    assert create_bbox_filter('a,b,c,d') is None
    assert create_bbox_filter('1,2,3') is None
    assert create_bbox_filter('1,2,3,d') is None
    assert create_bbox_filter('NaN,NaN,NaN,NaN') is None
    assert create_bbox_filter('650000,4500000,650000,5700000') is None
    assert create_bbox_filter('500000,5700000,650000,5700000') is None
    assert create_bbox_filter('650000,5700000,650000,5700000') is None
    assert_bbox_filter_equal(
        create_bbox_filter('699398,5785365,699498,5785465').to_dict(),
        GeoBoundingBox(
            geom={
                'left': 6.28279913,
                'bottom': 46.03129072,
                'right': 6.28369744,
                'top': 46.03191439,
            },
        ).to_dict(),
    )


def assert_bbox_filter_equal(f1, f2):
    assert 'geo_bounding_box' in f1
    assert 'geo_bounding_box' in f2

    assert f1['geo_bounding_box'].get('type') == f2['geo_bounding_box'].get('type')

    # assuming the property is named 'geom'
    bbox1 = f1['geo_bounding_box']['geom']
    bbox2 = f2['geo_bounding_box']['geom']
    assert bbox1['left'] == pytest.approx(bbox2['left'], abs=5e-8)
    assert bbox1['bottom'] == pytest.approx(bbox2['bottom'], abs=5e-8)
    assert bbox1['right'] == pytest.approx(bbox2['right'], abs=5e-8)
    assert bbox1['top'] == pytest.approx(bbox2['top'], abs=5e-8)
