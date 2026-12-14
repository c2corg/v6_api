import pytest

from c2corg_api.tests.contract import check_snapshot, contract
from c2corg_api.tests.search.__init__ import reset_search_index

OUTINGS_HEATMAP = ('GET', '/outings/map/heatmap')
OUTINGS_TRACKS = ('GET', '/outings/map/tracks')
ROUTES_HEATMAP = ('GET', '/routes/map/heatmap')
ROUTES_TRACKS = ('GET', '/routes/map/tracks')
WAYPOINTS_PEAKS = ('GET', '/waypoints/map/peaks')

# the whole world (EPSG:3857), a box with no outing nor route
WORLD = '-20000000,-20000000,20000000,20000000'
EMPTY = '0,0,10,10'
# around the documents of the contract tests (documents.POINT and LINE)
AROUND = '635000,5723000,637000,5724000'


@pytest.fixture
def searchable(session, documents):
    """Index the documents created through the API."""
    reset_search_index(session)


class TestMapOverlays:
    @contract(OUTINGS_HEATMAP, ROUTES_HEATMAP)
    def test_heatmap(self, browser, searchable):
        for kind in ('outings', 'routes'):
            response = browser.get(f'/{kind}/map/heatmap?bbox={WORLD}')
            check_snapshot(f'{kind}_map_heatmap', response)
            assert response.json['buckets']

    @contract(OUTINGS_TRACKS, ROUTES_TRACKS)
    def test_tracks(self, browser, searchable):
        for kind in ('outings', 'routes'):
            response = browser.get(f'/{kind}/map/tracks?bbox={EMPTY}')
            check_snapshot(f'{kind}_map_tracks', response)
            assert response.json == {'documents': [], 'truncated': False}

    @contract(OUTINGS_TRACKS, ROUTES_TRACKS)
    def test_tracks_of_documents(self, browser, documents):
        # the tracks of the outing and of the route, with their title and
        # activities, and the dates of the outing
        for kind in ('outings', 'routes'):
            response = browser.get(f'/{kind}/map/tracks?bbox={AROUND}&pl=en')
            check_snapshot(f'{kind}_map_tracks_documents', response)
            (track,) = response.json['documents']
            assert track['document_id'] == documents.ids[kind]
            assert response.json['truncated'] is False
            # the most recent ones: all of them
            response = browser.get(f'/{kind}/map/tracks?bbox={AROUND}&recent=5')
            assert len(response.json['documents']) == 1

    @contract(OUTINGS_HEATMAP, ROUTES_HEATMAP, OUTINGS_TRACKS, ROUTES_TRACKS)
    def test_missing_box(self, browser):
        for kind in ('outings', 'routes'):
            for path in ('heatmap', 'tracks'):
                response = browser.get(f'/{kind}/map/{path}', status=400)
                check_snapshot(f'{kind}_map_{path.split("?")[0]}_no_bbox', response)

    @contract(OUTINGS_HEATMAP, ROUTES_HEATMAP, OUTINGS_TRACKS, ROUTES_TRACKS)
    def test_turned_off(self, browser, monkeypatch):
        # TRACKS_OVERLAY_ENABLED=false: a 503 whatever the request, before the
        # servers are asked anything
        monkeypatch.setenv('TRACKS_OVERLAY_ENABLED', 'false')
        for kind in ('outings', 'routes'):
            for path in ('heatmap', 'tracks'):
                response = browser.get(f'/{kind}/map/{path}', status=503)
                check_snapshot(f'{kind}_map_{path}_turned_off', response)

    @contract(WAYPOINTS_PEAKS)
    def test_peaks(self, browser, documents):
        response = browser.get(f'/waypoints/map/peaks?bbox={EMPTY}')
        check_snapshot('waypoints_map_peaks', response)
        assert response.json == {'peaks': [], 'truncated': False}

        # the summit of the documents of the contract tests
        response = browser.get(f'/waypoints/map/peaks?bbox={AROUND}&pl=en')
        check_snapshot('waypoints_map_peaks_documents', response)
        (peak,) = response.json['peaks']
        assert peak[1:3] == ['summit', 3779]
        assert peak[5] == 'Mont Pourri'

        response = browser.get('/waypoints/map/peaks', status=400)
        check_snapshot('waypoints_map_peaks_no_bbox', response)
