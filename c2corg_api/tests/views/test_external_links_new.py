from datetime import UTC, datetime, timedelta

from c2corg_api.models.external_link import ExternalLink
from c2corg_api.models.link_check import LinkCheck, LinkHost
from c2corg_api.scripts.rebuild_text_references import rebuild_text_references
from c2corg_api.tests import auth_headers
from c2corg_api.tests.views.test_document_delete import docs  # noqa: F401
from c2corg_api.views.markdown import update_text_references


def _write(session, document, text, user_id=None, record_new=True):
    locale = document.locales[0]
    locale.description = text
    session.flush()
    update_text_references([locale], user_id, record_new)
    session.flush()


def _added(session, document_id):
    """The links of a document: {url: (added_at, added_by)}."""
    session.expire_all()
    return {
        link.url: (link.added_at, link.added_by)
        for link in session.query(ExternalLink).filter(
            ExternalLink.document_id == document_id
        )
    }


def _checked(session, url, **kwargs):
    host = url.split('/')[2]
    if session.get(LinkHost, host) is None:
        session.add(LinkHost(host=host, review=kwargs.pop('host_review', None)))
    session.add(
        LinkCheck(
            url=url,
            host=host,
            status=kwargs.pop('status', 'ok'),
            failures=0,
            last_seen_at=datetime.now(UTC),
            **kwargs,
        )
    )
    session.flush()


def test_added_kept_while_the_text_keeps_the_link(session, docs, user_ids):  # noqa: F811
    contributor, moderator = user_ids['contributor'], user_ids['moderator']
    route_id = docs.route1.document_id
    _write(session, docs.route1, '[a](http://a.example/)', contributor)
    (a_at, a_by) = _added(session, route_id)['http://a.example/']
    assert a_at is not None and a_by == contributor

    # another link, by another user: the first one keeps its date and author
    _write(
        session,
        docs.route1,
        'more [a](http://a.example/) [b](http://b.example/)',
        moderator,
    )
    added = _added(session, route_id)
    assert added['http://a.example/'] == (a_at, contributor)
    assert added['http://b.example/'][1] == moderator

    # removed, then added again: new
    _write(session, docs.route1, 'none', contributor)
    assert _added(session, route_id) == {}
    _write(session, docs.route1, '[a](http://a.example/)', moderator)
    assert _added(session, route_id)['http://a.example/'][1] == moderator


def _age(session, url, days=31):
    session.query(ExternalLink).filter(ExternalLink.url == url).update(
        {ExternalLink.added_at: datetime.now(UTC) - timedelta(days=days)}
    )
    session.flush()


def test_label_changed_to_another_site_is_new(session, docs, user_ids):  # noqa: F811
    contributor, moderator = user_ids['contributor'], user_ids['moderator']
    route_id = docs.route1.document_id
    url = 'http://spam.example/'
    _write(session, docs.route1, f'[a topo]({url})', moderator)
    _age(session, url)
    old = _added(session, route_id)[url]
    # another label, not an address: kept
    _write(session, docs.route1, f'[the topo]({url})', contributor)
    assert _added(session, route_id)[url] == old
    # the address of another site: added now, by its author
    _write(session, docs.route1, f'[trusted.org]({url})', contributor)
    at, by = _added(session, route_id)[url]
    assert by == contributor and datetime.now(UTC) - at < timedelta(minutes=5)
    # the same label again: kept
    _age(session, url)
    kept = _added(session, route_id)[url]
    _write(session, docs.route1, f'more [trusted.org]({url})', moderator)
    assert _added(session, route_id)[url] == kept
    # not by a restore
    _write(session, docs.route1, f'[a topo]({url})', moderator)
    _age(session, url)
    kept = _added(session, route_id)[url]
    _write(session, docs.route1, f'[other.org]({url})', record_new=False)
    assert _added(session, route_id)[url] == kept


def test_not_added_by_a_restore_nor_a_rebuild(session, docs, user_ids):  # noqa: F811
    route_id = docs.route1.document_id
    # not added now (a restore): no date
    _write(session, docs.route1, '[d](http://d.example/)', record_new=False)
    assert _added(session, route_id)['http://d.example/'] == (None, None)

    _write(session, docs.route1, '[a](http://a.example/)', user_ids['contributor'])
    kept = _added(session, route_id)['http://a.example/']
    # found again by the rebuild: the dates kept, a link found now has none
    docs.route1.locales[0].description = '[a](http://a.example/) [c](http://c.example/)'
    session.flush()
    rebuild_text_references(session, batch_size=1)
    added = _added(session, route_id)
    assert added['http://a.example/'] == kept
    assert added['http://c.example/'] == (None, None)


def test_added_by_the_api(client, session, user_ids):
    body = {
        'categories': ['site_info'],
        'activities': ['hiking'],
        'article_type': 'collab',
        'locales': [
            {'lang': 'fr', 'title': 'A', 'description': '[r](http://r.example/)'}
        ],
    }
    article_id = client.post_json(
        '/articles', body, headers=auth_headers(username='contributor'), status=200
    ).json['document_id']
    at, by = _added(session, article_id)['http://r.example/']
    assert by == user_ids['contributor']
    assert datetime.now(UTC) - at < timedelta(minutes=5)


def _list(client, query='?new=true'):
    return client.get(
        '/documents/external-links' + query,
        headers=auth_headers(username='moderator'),
        status=200,
    ).json


def test_new_links(client, session, docs, user_ids):  # noqa: F811
    contributor, moderator = user_ids['contributor'], user_ids['moderator']
    _write(
        session,
        docs.route1,
        '[n](http://new.example/) [o](http://old.example/) '
        '[g](http://genuine.example/) [t](http://trusted.example/x)',
        contributor,
    )
    _write(session, docs.waypoint1, '[m](http://moderator.example/)', moderator)
    # an outing is not collaborative
    _write(session, docs.outing1, '[x](http://outing.example/)', contributor)
    session.query(ExternalLink).filter(
        ExternalLink.url == 'http://old.example/'
    ).update({ExternalLink.added_at: datetime.now(UTC) - timedelta(days=31)})
    for url in (
        'http://new.example/',
        'http://old.example/',
        'http://moderator.example/',
        'http://outing.example/',
    ):
        _checked(session, url)
    _checked(session, 'http://genuine.example/', review='genuine')
    _checked(session, 'http://trusted.example/x', host_review='trusted')

    body = _list(client)
    # whatever its status, by a contributor, not reviewed, lately
    assert [link['url'] for link in body['links']] == ['http://new.example/']
    assert body['total'] == body['new_links'] == 1
    document = body['links'][0]['documents'][0]
    assert document['document_id'] == docs.route1.document_id
    assert document['added_by']['user_id'] == contributor
    assert document['added_at'] is not None
    assert body['links'][0]['new'] is True
    # counted in the other lists too, for the toggle, and tagged there
    every = _list(client, '?status=ok')
    assert every['new_links'] == 1
    assert {link['url']: link['new'] for link in every['links']} == {
        'http://new.example/': True,
        'http://old.example/': False,
        'http://moderator.example/': False,
    }

    # reviewed: no longer new
    client.post_json(
        '/documents/external-links/review',
        {'url': 'http://new.example/', 'review': 'genuine'},
        headers=auth_headers(username='moderator'),
        status=200,
    )
    assert _list(client)['new_links'] == 0


def test_new_links_other_site_labels(client, session, docs, user_ids):  # noqa: F811
    _write(
        session,
        docs.route1,
        '[trusted.org](http://spam.example/) [x](http://spam.example/) '
        '[www.ok.example](http://ok.example/a)',
        user_ids['contributor'],
    )
    _checked(session, 'http://spam.example/')
    _checked(session, 'http://ok.example/a')
    documents = {link['url']: link['documents'][0] for link in _list(client)['links']}
    assert documents['http://spam.example/']['other_site_labels'] == ['trusted.org']
    assert documents['http://ok.example/a']['other_site_labels'] == []


def test_new_links_last_added_first(client, session, docs, user_ids):  # noqa: F811
    contributor = user_ids['contributor']
    _write(session, docs.route1, '[a](http://a.example/)', contributor)
    _write(session, docs.waypoint1, '[b](http://b.example/)', contributor)
    session.query(ExternalLink).filter(ExternalLink.url == 'http://a.example/').update(
        {ExternalLink.added_at: datetime.now(UTC) - timedelta(days=2)}
    )
    _checked(session, 'http://a.example/', status='dead')
    _checked(session, 'http://b.example/')
    assert [link['url'] for link in _list(client)['links']] == [
        'http://b.example/',
        'http://a.example/',
    ]


def test_a_video_keeps_who_added_it_as_written(session, docs, user_ids):  # noqa: F811
    # stored as written before the videos were canonical (#2978): the same
    # link, saved again by somebody else or rebuilt, keeps its date and author
    contributor, moderator = user_ids['contributor'], user_ids['moderator']
    written = 'https://youtu.be/3xMk3RNSbcc?si=tracker'
    canonical = 'https://www.youtube.com/watch?v=3xMk3RNSbcc'
    locale = docs.route1.locales[0]
    locale.description = f'[v]({written})'
    session.flush()
    when = datetime(2026, 1, 2, tzinfo=UTC)
    session.add(
        ExternalLink(
            document_locale_id=locale.id,
            document_id=docs.route1.document_id,
            lang=locale.lang,
            url=written,
            host='youtu.be',
            label='v',
            added_at=when,
            added_by=contributor,
        )
    )
    session.flush()

    update_text_references([locale], moderator)
    session.flush()

    assert _added(session, docs.route1.document_id) == {canonical: (when, contributor)}


def test_a_video_keeps_who_added_it_whatever_label_is_kept(session, docs, user_ids):  # noqa: F811
    # two addresses of one video: the first added keeps the date and author,
    # the label kept (the address of a site) may be the one of the other
    contributor, moderator = user_ids['contributor'], user_ids['moderator']
    first = 'https://youtu.be/3xMk3RNSbcc?si=tracker'
    second = 'https://www.youtube.com/watch?v=3xMk3RNSbcc&feature=share'
    canonical = 'https://www.youtube.com/watch?v=3xMk3RNSbcc'
    locale = docs.route1.locales[0]
    locale.description = f'[v]({first}) [trusted.org]({second})'
    session.flush()
    when = datetime(2026, 1, 2, tzinfo=UTC)
    for url, label, added_at in (
        (first, 'v', when),
        (second, 'trusted.org', datetime(2026, 3, 4, tzinfo=UTC)),
    ):
        session.add(
            ExternalLink(
                document_locale_id=locale.id,
                document_id=docs.route1.document_id,
                lang=locale.lang,
                url=url,
                host=url.split('/')[2],
                label=label,
                added_at=added_at,
                added_by=contributor,
            )
        )
    session.flush()

    update_text_references([locale], moderator)
    session.flush()

    assert _added(session, docs.route1.document_id) == {canonical: (when, contributor)}
