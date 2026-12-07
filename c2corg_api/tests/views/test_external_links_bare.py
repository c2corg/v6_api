"""The addresses written alone in the texts: links as the others, with no label."""

from datetime import UTC, datetime

from c2corg_api.linkcheck import checker, rel
from c2corg_api.models.external_link import ExternalLink
from c2corg_api.models.link_check import LinkCheck, LinkHost
from c2corg_api.tests import auth_headers
from c2corg_api.tests.views.test_external_links_field import _checked


def _article(client, description):
    body = {
        'categories': ['site_info'],
        'activities': ['hiking'],
        'article_type': 'collab',
        'locales': [{'lang': 'fr', 'title': 'A', 'description': description}],
    }
    return client.post_json(
        '/articles', body, headers=auth_headers(username='contributor'), status=200
    ).json['document_id']


def _labels(session, document_id):
    session.expire_all()
    return {
        link.url: link.label
        for link in session.query(ExternalLink).filter(
            ExternalLink.document_id == document_id
        )
    }


def test_tracked_checked_and_listed(client, session):
    article_id = _article(
        client,
        'Le refuge : https://refuge.example/. Météo www.meteo.example, '
        '[le topo](https://topo.example/) et https://topo.example/',
    )

    # tracked: the address alone has no label, www. leads to https
    assert _labels(session, article_id) == {
        'https://refuge.example/': None,
        'https://www.meteo.example': None,
        'https://topo.example/': 'le topo',
    }

    # then checked as the other links
    checker.sync_link_checks(session, datetime.now(UTC))
    assert {
        check.url
        for check in session.query(LinkCheck).filter(
            LinkCheck.url.in_(_labels(session, article_id))
        )
    } == {
        'https://refuge.example/',
        'https://www.meteo.example',
        'https://topo.example/',
    }

    # and listed for the moderators: the labels, written alone or not
    for host in ('refuge.example', 'www.meteo.example', 'topo.example'):
        session.get(LinkHost, host).robots_fetched_at = datetime.now(UTC)
    session.flush()
    body = client.get(
        '/documents/external-links?status=unchecked',
        headers=auth_headers(username='moderator'),
        status=200,
    ).json
    documents = {
        link['url']: (document['labels'], document['bare'])
        for link in body['links']
        for document in link['documents']
        if document['document_id'] == article_id
    }
    assert documents == {
        'https://refuge.example/': ([], True),
        'https://www.meteo.example': ([], True),
        'https://topo.example/': (['le topo'], False),
    }


def test_credited_when_known(client, session):
    article_id = _article(
        client, 'Voir www.refuge.example/page et https://other.example/'
    )

    def links():
        return client.get(f'/articles/{article_id}?cook=fr', status=200).json['cooked'][
            'description'
        ]

    assert links().count('rel="nofollow ugc"') == 2

    # a link written www. is credited as its https address
    _checked(session, 'https://www.refuge.example/page')
    rel.invalidate(session, ['https://www.refuge.example/page'])
    cooked = links()
    assert (
        '<a href="https://www.refuge.example/page">www.refuge.example/page</a>'
        in cooked
    )
    assert cooked.count('rel="nofollow ugc"') == 1
