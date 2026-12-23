import pytest

from c2corg_api.tests.contract import check_snapshot, contract


@pytest.mark.usefixtures('discourse')
class TestForumTopicWrites:
    @contract(('POST', '/forum/topics'))
    def test_refused(self, browser):
        body = {'document_id': 9999999, 'lang': 'en'}
        response = browser.post('/forum/topics', body, status=403)
        check_snapshot('forum_topics_anonymous', response)
        response = browser.post('/forum/topics', body, user='contributor', status=400)
        check_snapshot('forum_topics_unknown_document', response)


@pytest.mark.usefixtures('documents')
class TestImageListWrites:
    @contract(('POST', '/images/list'))
    def test_refused(self, browser):
        response = browser.post('/images/list', {'images': []}, status=403)
        check_snapshot('images_list_anonymous', response)
        response = browser.post(
            '/images/list',
            {'images': [{'filename': 1}]},
            user='contributor',
            status=422,
        )
        check_snapshot('images_list_invalid', response)


@pytest.mark.usefixtures('documents')
class TestCookerAndCoverageWrites:
    @contract(('POST', '/cooker'))
    def test_cooker(self, browser):
        response = browser.post('/cooker', {'lang': 'en', 'description': '**bold**'})
        check_snapshot('cooker', response)
        assert response.json == {
            'lang': 'en',
            'description': '<p><strong>bold</strong></p>',
        }
        # refused by the schema of the body (#2878)
        response = browser.post('/cooker', ['**bold**'], status=422)
        check_snapshot('cooker_not_an_object', response)

    @contract(('POST', '/getpolygoncoverage'))
    def test_invalid_polygon(self, browser):
        # not a GeoJSON geometry: refused by the checks of the route
        body = {'geom_detail': 'not geojson'}
        response = browser.post('/getpolygoncoverage', body, status=400)
        check_snapshot('getpolygoncoverage_invalid', response)
        # no geom_detail: refused by the schema of the body (#2878)
        response = browser.post('/getpolygoncoverage', {}, status=422)
        check_snapshot('getpolygoncoverage_no_geom_detail', response)


@pytest.mark.usefixtures('documents')
class TestLinkSuggestionsMatch:
    @contract(('POST', '/documents/link-suggestions/match'))
    def test_match(self, browser):
        path = '/documents/link-suggestions/match'
        body = {'document_type': 'r', 'lang': 'fr', 'fields': {'description': 'Rien.'}}
        response = browser.post(path, body, status=403)
        check_snapshot('link_suggestions_match_anonymous', response)
        response = browser.post(path, body, user='contributor')
        check_snapshot('link_suggestions_match', response)
        assert response.json == {'analysed': True, 'suggestions': []}
        response = browser.post(path, {'lang': 'fr'}, user='contributor', status=422)
        check_snapshot('link_suggestions_match_invalid', response)
