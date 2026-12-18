from datetime import UTC, datetime

from c2corg_api.linkcheck import checker, rel
from c2corg_api.linkcheck import fetch as f
from c2corg_api.models.external_link import ExternalLink
from c2corg_api.models.link_check import LinkCheck, LinkHost
from c2corg_api.scripts.rebuild_text_references import rebuild_text_references
from c2corg_api.tests import auth_headers
from c2corg_api.tests.views.test_document_delete import docs  # noqa: F401
from c2corg_api.views.markdown import field_url, update_field_links


def _set_url(session, document, url, user_id=None, record_new=True):
    document.url = url
    session.flush()
    update_field_links([document], user_id, record_new)
    session.flush()


def _fields(session, document_id):
    """The links of the address fields of a document: {field: (url, added_by)}."""
    session.expire_all()
    return {
        link.field: (link.url, link.added_by, link.added_at is not None)
        for link in session.query(ExternalLink).filter(
            ExternalLink.document_id == document_id, ExternalLink.field.isnot(None)
        )
    }


def _checked(session, url, **kwargs):
    host = url.split('/')[2]
    if session.get(LinkHost, host) is None:
        session.add(LinkHost(host=host))
    session.add(
        LinkCheck(
            url=url,
            host=host,
            status=kwargs.pop('status', 'ok'),
            failures=0,
            last_seen_at=datetime.now(UTC),
            last_ok_at=kwargs.pop('last_ok_at', datetime.now(UTC)),
            **kwargs,
        )
    )
    session.flush()


def test_field_url():
    assert field_url(' https://refuge.example/ ') == 'https://refuge.example/'
    # a bare domain: https, as the UI links it
    assert field_url('www.refuge.example/page') == 'https://www.refuge.example/page'
    # not a link: another scheme, an email address, a text, empty
    assert field_url('mailto:a@refuge.example') is None
    assert field_url('a@refuge.example') is None
    assert field_url('en travaux') is None
    assert field_url('') is None
    assert field_url(None) is None


def test_field_links_recorded(session, docs, user_ids):  # noqa: F811
    contributor, moderator = user_ids['contributor'], user_ids['moderator']
    hut = docs.waypoint1
    # a summit does not show the field: its old address is not a link
    _set_url(session, hut, 'https://summit.example/', contributor)
    assert _fields(session, hut.document_id) == {}
    hut.waypoint_type = 'hut'
    _set_url(session, hut, 'https://refuge.example/', contributor)
    assert _fields(session, hut.document_id) == {
        'url': ('https://refuge.example/', contributor, True)
    }
    row = session.query(ExternalLink).filter_by(document_id=hut.document_id).one()
    assert (row.document_locale_id, row.lang, row.host) == (
        None,
        None,
        'refuge.example',
    )

    # saved again unchanged: kept; changed: new
    update_field_links([hut], moderator)
    assert _fields(session, hut.document_id)['url'][1] == contributor
    _set_url(session, hut, 'https://new-refuge.example/', moderator)
    assert _fields(session, hut.document_id)['url'][:2] == (
        'https://new-refuge.example/',
        moderator,
    )

    # no link any more
    _set_url(session, hut, 'en travaux', moderator)
    assert _fields(session, hut.document_id) == {}

    # a book, and a restore (no date)
    _set_url(session, docs.book1, 'https://editions.example/topo', record_new=False)
    assert _fields(session, docs.book1.document_id) == {
        'url': ('https://editions.example/topo', None, False)
    }


def test_field_links_by_the_api_and_the_rebuild(client, session, docs, user_ids):  # noqa: F811
    body = {
        'waypoint_type': 'hut',
        'custodianship': 'accessible_when_wardened',
        'elevation': 2000,
        'geometry': {'geom': '{"type": "Point", "coordinates": [635956, 5723604]}'},
        'url': 'https://hut.example/',
        'locales': [{'lang': 'fr', 'title': 'Refuge'}],
    }
    hut_id = client.post_json(
        '/waypoints', body, headers=auth_headers(username='contributor'), status=200
    ).json['document_id']
    assert _fields(session, hut_id) == {
        'url': ('https://hut.example/', user_ids['contributor'], True)
    }

    # a waypoint whose address was set by SQL: found by the rebuild, no date
    # (the rebuild detaches the objects of the session: the id first)
    waypoint2_id = docs.waypoint2.document_id
    docs.waypoint2.waypoint_type = 'gite'
    docs.waypoint2.url = 'https://sql.example/'
    # a bare domain set by SQL: found too, as https
    book_id = docs.book1.document_id
    docs.book1.url = 'editions.example'
    session.query(ExternalLink).filter_by(document_id=hut_id).delete()
    session.flush()
    rebuild_text_references(session, batch_size=1)
    assert _fields(session, waypoint2_id) == {
        'url': ('https://sql.example/', None, False)
    }
    assert _fields(session, book_id) == {
        'url': ('https://editions.example', None, False)
    }
    assert _fields(session, hut_id) == {'url': ('https://hut.example/', None, False)}


def test_url_credited(client, session, docs, user_ids):  # noqa: F811
    # a hut: its schema has the field (not a summit's)
    hut = docs.waypoint1
    hut.waypoint_type = 'hut'
    hut.custodianship = 'accessible_when_wardened'
    _set_url(session, hut, 'https://refuge.example/', user_ids['contributor'])

    def credited():
        return client.get(f'/waypoints/{hut.document_id}?cook=fr', status=200).json[
            'url_credited'
        ]

    # not checked yet: nofollow
    assert credited() is False
    # checked fine: as the checker does, the page is rendered again
    _checked(session, 'https://refuge.example/')
    rel.invalidate(session, ['https://refuge.example/'])
    assert credited() is True
    # not cooked: not asked
    assert 'url_credited' not in client.get(f'/waypoints/{hut.document_id}').json


def test_listed_and_replaced(client, session, docs, user_ids, monkeypatch):  # noqa: F811
    hut = docs.waypoint1
    hut.waypoint_type = 'hut'
    _set_url(session, hut, 'http://refuge.example/', user_ids['contributor'])
    _checked(
        session,
        'http://refuge.example/',
        status='moved',
        final_url='https://refuge.example/',
        permanent=True,
    )
    session.get(LinkHost, 'refuge.example').robots_fetched_at = datetime.now(UTC)
    session.flush()
    body = client.get(
        '/documents/external-links?status=moved',
        headers=auth_headers(username='moderator'),
        status=200,
    ).json
    document = body['links'][0]['documents'][0]
    assert (document['document_id'], document['fields'], document['langs']) == (
        hut.document_id,
        ['url'],
        [],
    )

    answer = f.Answer(
        url='http://refuge.example/',
        urls=['http://refuge.example/', 'https://refuge.example/'],
        statuses=[301, 200],
        http_status=200,
        content_type='text/html',
        title='Refuge',
    )
    monkeypatch.setattr(
        checker, 'fetch', lambda url, read_body=True, timeout=None: answer
    )
    result = client.post_json(
        '/documents/external-links/replace',
        {'url': 'http://refuge.example/', 'new_url': 'https://refuge.example/'},
        headers=auth_headers(username='moderator'),
        status=200,
    ).json
    assert result['documents'] == [hut.document_id]
    assert result['skipped'] == []
    session.expire_all()
    assert session.get(type(hut), hut.document_id).url == 'https://refuge.example/'
    # its link follows: added by the moderator (not a new link to review)
    assert _fields(session, hut.document_id)['url'][:2] == (
        'https://refuge.example/',
        user_ids['moderator'],
    )


def test_bare_domain_replaced(client, session, docs, user_ids, monkeypatch):  # noqa: F811
    # written without https://: linked to https:// (as the UI), replaced too
    hut = docs.waypoint1
    hut.waypoint_type = 'hut'
    _set_url(session, hut, 'refuge.example', user_ids['contributor'])
    assert _fields(session, hut.document_id)['url'][0] == 'https://refuge.example'
    _checked(
        session,
        'https://refuge.example',
        status='moved',
        final_url='https://www.refuge.example/',
        permanent=True,
    )
    session.get(LinkHost, 'refuge.example').robots_fetched_at = datetime.now(UTC)
    session.flush()
    answer = f.Answer(
        url='https://refuge.example',
        urls=['https://refuge.example', 'https://www.refuge.example/'],
        statuses=[301, 200],
        http_status=200,
        content_type='text/html',
        title='Refuge',
    )
    monkeypatch.setattr(
        checker, 'fetch', lambda url, read_body=True, timeout=None: answer
    )
    result = client.post_json(
        '/documents/external-links/replace',
        {'url': 'https://refuge.example', 'new_url': 'https://www.refuge.example/'},
        headers=auth_headers(username='moderator'),
        status=200,
    ).json
    assert (result['documents'], result['skipped']) == ([hut.document_id], [])
    session.expire_all()
    assert session.get(type(hut), hut.document_id).url == 'https://www.refuge.example/'
