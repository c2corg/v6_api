"""The API documentation: Swagger UI at /docs, ReDoc at /redoc (#2878)."""

import re
from pathlib import Path

from starlette.testclient import TestClient

from c2corg_api.app import create_fastapi_app
from c2corg_api.tests.client import Client
from c2corg_api.web import openapi

ON = {'api.openapi': 'true'}


def _client(settings=None):
    return Client(create_fastapi_app(settings or {}))


class TestDocs:
    def test_swagger_ui(self):
        response = _client(ON).get('/docs')
        assert response.content_type == 'text/html'
        assert "url: '/openapi.json'" in response.text
        assert 'swagger-ui' in response.text
        # the token is an Authorization header: no OAuth2 redirection
        assert 'oauth2RedirectUrl' not in response.text
        _client(ON).get('/docs/oauth2-redirect', status=404)

    def test_redoc(self):
        response = _client(ON).get('/redoc')
        assert response.content_type == 'text/html'
        assert 'spec-url="/openapi.json"' in response.text

    def test_root_path(self):
        # behind a proxy serving the API under a path, the UI reads the
        # document there
        client = TestClient(create_fastapi_app(ON), root_path='/api')
        assert "url: '/api/openapi.json'" in client.get('/api/docs').text

    def test_off(self):
        # as without the documentation: the 404 of the API
        for settings in ({}, {'api.openapi': 'false'}):
            for path in ('/docs', '/redoc', '/openapi.json'):
                response = _client(settings).get(path, status=404)
                assert response.json['errors'][0]['description'] == path

    def test_out_of_the_document(self):
        document = _client(ON).get('/openapi.json').json
        for path in ('/docs', '/redoc', '/openapi.json'):
            assert path not in document['paths']

    def test_cors(self):
        # the document is read from the allowed origins (a client generator in
        # the browser), as any route
        origin = 'http://localhost:6553'
        response = _client(ON).get('/openapi.json', headers={'Origin': origin})
        assert response.headers['Access-Control-Allow-Origin'] == origin


class TestTryItOut:
    # "Try it out" on https://api.camptocamp.org/docs: browsers send the
    # page's Origin on its writes, which the API refuses (400) unless allowed
    URL = 'https://api.camptocamp.org'
    SETTINGS = {**ON, 'api.openapi.server_url': URL + '/'}

    def _login(self, settings, origin):
        # an invalid body: the origin is checked first (400), then the body
        # (422), without the database
        return _client(settings).post_json(
            '/users/login', {}, headers={'Origin': origin}, status='*'
        )

    def test_the_origin_of_the_docs_is_allowed(self):
        assert self._login(self.SETTINGS, self.URL).status_code == 422
        response = _client(self.SETTINGS).options(
            '/users/login',
            headers={'Origin': self.URL, 'Access-Control-Request-Method': 'POST'},
        )
        assert response.headers['Access-Control-Allow-Origin'] == self.URL

    def test_only_with_the_docs(self):
        # without the documentation, or another origin: refused
        settings = {'api.openapi.server_url': self.URL}
        assert self._login(settings, self.URL).status_code == 400
        assert self._login(self.SETTINGS, 'https://evil.example').status_code == 400
        assert self._login(ON, self.URL).status_code == 400

    def test_docs_origins(self):
        assert openapi.docs_origins({}) == ()
        for url in ('', 'api.camptocamp.org', 'ftp://api.camptocamp.org'):
            assert openapi.docs_origins({'api.openapi.server_url': url}) == ()
        url = {'api.openapi.server_url': 'https://api.preprod.camptocamp.org/v1/'}
        assert openapi.docs_origins(url) == ('https://api.preprod.camptocamp.org',)


class TestDocument:
    def test_cache_control(self):
        # kept a few minutes: no cache in front of the API
        response = _client(ON).get('/openapi.json')
        assert response.headers['Cache-Control'] == openapi.CACHE_CONTROL
        # with or without Origin: a copy must not answer another origin
        assert response.headers['Vary'] == 'Origin'
        origin = 'http://localhost:6553'
        response = _client(ON).get('/openapi.json', headers={'Origin': origin})
        assert response.headers['Vary'] == 'Origin'
        assert response.headers['Access-Control-Allow-Origin'] == origin
        # the pages and the routes of the API: not cached
        assert 'Cache-Control' not in _client(ON).get('/docs').headers

    def test_info(self):
        info = _client(ON).get('/openapi.json').json['info']
        assert info['title'] == 'camptocamp.org API'
        assert info['version'] == openapi.version({})
        assert 'github.com/c2corg/v6_api' in info['description']

    def test_no_servers(self):
        document = _client(ON).get('/openapi.json').json
        assert 'servers' not in document
        settings = {**ON, 'api.openapi.server_url': ''}
        assert 'servers' not in _client(settings).get('/openapi.json').json

    def test_servers(self):
        settings = {**ON, 'api.openapi.server_url': 'https://api.camptocamp.org'}
        document = _client(settings).get('/openapi.json').json
        assert document['servers'] == [{'url': 'https://api.camptocamp.org'}]
        # the setting only, whatever the root path of the server
        client = TestClient(create_fastapi_app(settings), root_path='/api')
        document = client.get('/api/openapi.json').json()
        assert document['servers'] == [{'url': 'https://api.camptocamp.org'}]


class TestVersion:
    def test_package(self, monkeypatch):
        monkeypatch.setattr(openapi.metadata, 'version', lambda name: '6.1.0')
        assert openapi.version({'cache_version': 'abc123'}) == '6.1.0'

    def test_cache_version(self, monkeypatch):
        # no installed package: the commit
        def missing(name):
            raise openapi.metadata.PackageNotFoundError(name)

        monkeypatch.setattr(openapi.metadata, 'version', missing)
        assert openapi.version({'cache_version': 'abc123'}) == 'abc123'
        assert openapi.version({}) == '0'


class TestGuide:
    """The guide to the API heads the document (#2878, phase 6)."""

    SECTIONS = (
        'Overview',
        'Terms of use',
        'Authentication',
        'Rate limiting',
        'Refused requests',
        'Timeouts and limits',
        'Errors',
        'Editing documents',
        'Languages',
        'Pagination',
        'Caching',
        'CORS',
        'Search filters',
        'Stability',
    )

    def test_description(self):
        description = _client(ON).get('/openapi.json').json['info']['description']
        for section in self.SECTIONS:
            assert f'\n## {section}\n' in f'\n{description}'
        # the title is the document's own
        assert not description.startswith('# ')
        # the base URL, in its own line of the overview
        assert re.search(
            r'^- \*\*Base URL\*\*: `https://api\.camptocamp\.org`', description, re.M
        )
        assert 'Authorization: JWT token="<token>"' in description

    def test_package_data(self):
        # read from the package, as installed (the Docker image has no docs/)
        guide = openapi.resources.files('c2corg_api.web') / openapi.GUIDE
        assert guide.is_file()
        # and linked from docs/api.md
        docs = Path(__file__).parents[2] / 'docs' / 'api.md'
        assert '](../c2corg_api/web/api_guide.md)' in docs.read_text()

    def test_fallback(self, monkeypatch):
        # a package built without its data: a short description
        monkeypatch.setattr(openapi, 'GUIDE', 'missing.md')
        assert openapi.description() == openapi.FALLBACK_DESCRIPTION
