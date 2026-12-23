import json
from datetime import date
from types import SimpleNamespace

import pytest

from c2corg_api.models.area import Area
from c2corg_api.models.article import Article
from c2corg_api.models.book import Book
from c2corg_api.models.image import Image
from c2corg_api.models.outing import Outing
from c2corg_api.models.route import Route
from c2corg_api.models.topo_map import TopoMap
from c2corg_api.models.user_profile import UserProfile
from c2corg_api.models.waypoint import Waypoint
from c2corg_api.scripts.initializees import ES_MAPPINGS_DIR
from c2corg_api.search.mapping_types import QueryableMixin
from c2corg_api.search.mappings.area_mapping import SearchArea
from c2corg_api.search.mappings.article_mapping import SearchArticle
from c2corg_api.search.mappings.book_mapping import SearchBook
from c2corg_api.search.mappings.image_mapping import SearchImage
from c2corg_api.search.mappings.outing_mapping import SearchOuting
from c2corg_api.search.mappings.route_mapping import SearchRoute
from c2corg_api.search.mappings.topo_map_mapping import SearchTopoMap
from c2corg_api.search.mappings.user_mapping import SearchUser
from c2corg_api.search.mappings.waypoint_mapping import SearchWaypoint
from c2corg_api.search.mappings.xreport_mapping import SearchXreport


def test_waypoint_mapping():
    _test_mapping(SearchWaypoint, Waypoint)

    queryable_fields = SearchWaypoint.queryable_fields
    assert 'walt' in queryable_fields
    assert queryable_fields['walt']._range
    assert 'wtyp' in queryable_fields
    assert queryable_fields['wtyp']._enum is not None
    assert 'wrock' in queryable_fields
    assert queryable_fields['wrock']._enum is not None
    assert 'plift' in queryable_fields
    assert queryable_fields['plift']._is_bool


def test_route_mapping():
    _test_mapping(SearchRoute, Route)

    queryable_fields = SearchRoute.queryable_fields
    assert 'rmina' in queryable_fields
    assert queryable_fields['rmina']._range
    assert 'act' in queryable_fields
    assert queryable_fields['act']._enum is not None
    assert 'dhei' in queryable_fields
    assert 'ralt' in queryable_fields
    assert queryable_fields['trk']._is_bool


def test_outing_mapping():
    _test_mapping(SearchOuting, Outing)

    queryable_fields = SearchOuting.queryable_fields
    assert 'date' in queryable_fields
    assert queryable_fields['date']._date_range
    assert 'act' in queryable_fields
    assert queryable_fields['act']._enum is not None
    assert queryable_fields['trk']._is_bool
    assert queryable_fields['odays']._range


def test_outing_days():
    def outing(start, end):
        return SimpleNamespace(date_start=start, date_end=end)

    assert SearchOuting.days_of(outing(date(2026, 12, 5), date(2026, 12, 5))) == 1
    assert SearchOuting.days_of(outing(date(2026, 10, 28), date(2026, 11, 1))) == 5
    assert SearchOuting.days_of(outing(date(2026, 12, 5), None)) is None


def test_area_mapping():
    _test_mapping(SearchArea, Area)

    queryable_fields = SearchArea.queryable_fields
    assert 'atyp' in queryable_fields


def test_image_mapping():
    _test_mapping(SearchImage, Image)

    queryable_fields = SearchImage.queryable_fields
    assert 'idate' in queryable_fields
    assert queryable_fields['idate']._date
    assert 'act' in queryable_fields
    assert queryable_fields['act']._enum is not None


def test_article_mapping():
    _test_mapping(SearchArticle, Article)

    queryable_fields = SearchArticle.queryable_fields
    assert 'act' in queryable_fields
    assert 'acat' in queryable_fields
    assert 'atyp' in queryable_fields


def test_book_mapping():
    _test_mapping(SearchBook, Book)

    queryable_fields = SearchBook.queryable_fields
    assert 'btyp' in queryable_fields
    assert 'act' in queryable_fields


def test_map_mapping():
    _test_mapping(SearchTopoMap, TopoMap)


def test_userprofile_mapping():
    _test_mapping(SearchUser, UserProfile)


def _test_mapping(search_model, model):
    """Test that the fields in a search model (e.g. SearchWaypoint) match
    the fields in the corresponding model (e.g. Waypoint).
    """
    fields = search_model.FIELDS
    mapping_fields = search_model._doc_type.mapping
    for field in fields:
        assert hasattr(model, field)
        assert field in mapping_fields
        mapping_field = mapping_fields[field]

        if isinstance(mapping_field, QueryableMixin):
            if hasattr(mapping_field, '_model_field'):
                assert mapping_field._model_field is getattr(model, field)
            if hasattr(mapping_field, '_enum_range'):
                assert not mapping_field._enum_range, (
                    f'Field {field} should be listed as ENUM_RANGE_FIELDS'
                )

    enum_range_fields = (
        search_model.ENUM_RANGE_FIELDS
        if hasattr(search_model, 'ENUM_RANGE_FIELDS')
        else []
    )
    for field in enum_range_fields:
        assert hasattr(model, field)
        assert field in mapping_fields
        mapping_field = mapping_fields[field]

        if isinstance(mapping_field, QueryableMixin):
            if hasattr(mapping_field, '_model_field'):
                assert mapping_field._model_field is getattr(model, field)

    queryable_fields = search_model.queryable_fields
    assert 'qa' in queryable_fields
    assert queryable_fields['qa']._enum
    assert 'l' in queryable_fields
    assert queryable_fields['l']._enum
    assert 'a' in queryable_fields
    assert queryable_fields['a']._is_id


@pytest.mark.parametrize(
    'search_model, mapping_file',
    [
        (SearchArea, 'a'),
        (SearchArticle, 'c'),
        (SearchBook, 'b'),
        (SearchImage, 'i'),
        (SearchOuting, 'o'),
        (SearchRoute, 'r'),
        (SearchTopoMap, 'm'),
        (SearchUser, 'u'),
        (SearchWaypoint, 'w'),
        (SearchXreport, 'x'),
    ],
)
def test_queryable_enum_fields_are_keywords(search_model, mapping_file):
    """The enum filters are exact `term` queries, so the indexed values must
    not be analyzed: with a `text` field `NE` is stored as `ne` and a filter
    on `NE` (the orientations) never matches.
    """
    path = ES_MAPPINGS_DIR / f'{mapping_file}.json'
    properties = json.loads(path.read_text())['properties']

    for field_name, field in search_model.queryable_fields.items():
        if not hasattr(field, '_enum') or getattr(field, '_enum_range', False):
            continue
        assert properties[field._name]['type'] == 'keyword', (
            f'{field._name} (filter `{field_name}`) must be a keyword in {path.name}'
        )
