from c2corg_api.models.document import Document
from c2corg_api.models.document_history import DocumentVersion, HistoryMetaData
from c2corg_api.tests import auth_headers
from c2corg_api.tests.views.test_document_delete import docs  # noqa: F401
from c2corg_api.views.markdown import update_text_references
from c2corg_api.views.site_addresses import (
    REWRITE_COMMENT,
    _text_rewrite,
    make_resolver,
)


def _write(session, document, text):
    locale = document.locales[0]
    locale.description = text
    session.flush()
    update_text_references([locale])
    session.flush()


def _list(client, username='moderator', status=200):
    return client.get(
        '/documents/site-addresses',
        headers=auth_headers(username=username),
        status=status,
    )


def _rewrite(client, document_id, username='moderator', status=200):
    return client.post_json(
        '/documents/site-addresses/rewrite',
        {'document_id': document_id},
        headers=auth_headers(username=username),
        status=status,
    )


def test_unsafe_in_code(docs):  # noqa: F811
    resolve = make_resolver({docs.route2.document_id})
    url = f'https://www.camptocamp.org/routes/{docs.route2.document_id}'
    assert _text_rewrite(f'see [r]({url})', resolve)[0] == (
        f'see [[routes/{docs.route2.document_id}|r]]'
    )
    # in a code span: not a link, left as it is (unsafe)
    assert _text_rewrite(f'`[r]({url})`', resolve) is None
    # a link to a missing document only: nothing to rewrite, not unsafe
    missing = 'https://www.camptocamp.org/routes/99999999'
    assert _text_rewrite(f'[m]({missing})', resolve) is False
    # a link and an image of the same document: the image is not rewritten,
    # and the check accepts no link that was not there
    assert _text_rewrite(f'[r]({url}) ![i]({url})', resolve)[0] == (
        f'[[routes/{docs.route2.document_id}|r]] ![i]({url})'
    )


def test_list_and_rewrite(client, session, docs, user_ids):  # noqa: F811
    waypoint = docs.waypoint1.document_id
    outing = docs.outing1.document_id
    _write(
        session,
        docs.route1,
        f'[s](https://www.camptocamp.org/summits/{waypoint}/fr/x) '
        f'[o](https://www.camptocamp.org/outings/{outing}?a=1) '
        f'[h](https://www.camptocamp.org/routes/{waypoint}/history/fr) '
        '[m](https://www.camptocamp.org/routes/999999)',
    )
    # an outing writing one: left to its author
    _write(
        session, docs.outing1, f'[s](https://www.camptocamp.org/waypoints/{waypoint})'
    )

    body = _list(client).json
    assert body['total'] == 1
    entry = body['documents'][0]
    assert entry['document_id'] == docs.route1.document_id
    assert {(r['address'].split('/')[3], r['link']) for r in entry['rewrites']} == {
        ('summits', f'waypoints/{waypoint}'),
        ('outings', f'outings/{outing}'),
    }
    assert entry['unsafe'] == []

    answer = _rewrite(client, docs.route1.document_id).json
    assert (answer['rewritten'], answer['unsafe']) == (2, [])
    session.expire_all()
    route = session.get(Document, docs.route1.document_id)
    text = route.locales[0].description
    assert f'[[waypoints/{waypoint}|s]]' in text
    assert f'[[outings/{outing}|o]]' in text
    # the other pages and the missing documents as they were
    assert f'/routes/{waypoint}/history/fr' in text
    assert '/routes/999999' in text
    # a version by the moderator, with its comment: in the recent changes as
    # any edit (the activity feed shows no edit of a route)
    meta = (
        session.query(HistoryMetaData)
        .join(
            DocumentVersion, DocumentVersion.history_metadata_id == HistoryMetaData.id
        )
        .filter(DocumentVersion.document_id == docs.route1.document_id)
        .order_by(HistoryMetaData.id.desc())
        .first()
    )
    assert (meta.comment, meta.user_id) == (REWRITE_COMMENT, user_ids['moderator'])
    # nothing left to rewrite (only the other pages and the missing one)
    entry = _list(client).json['documents'][0]
    assert entry['rewrites'] == []
    _rewrite(client, docs.route1.document_id, status=400)


def test_refused(client, docs):  # noqa: F811
    _rewrite(client, docs.outing1.document_id, status=400)
    _rewrite(client, 999999, status=400)
    _rewrite(client, docs.route1.document_id, username='contributor', status=403)
    _list(client, username='contributor', status=403)


def test_document_link(client, session, docs):  # noqa: F811
    waypoint = docs.waypoint1
    body = client.get(
        f'/documents/link/{waypoint.document_id}?lang=fr', status=200
    ).json
    assert body['link'] == f'waypoints/{waypoint.document_id}'
    assert body['document_type'] == 'w'
    assert body['title'] == waypoint.locales[0].title

    # a merged document: its target
    docs.route2.redirects_to = docs.route3.document_id
    session.flush()
    body = client.get(f'/documents/link/{docs.route2.document_id}', status=200).json
    assert (body['document_id'], body['link']) == (
        docs.route3.document_id,
        f'routes/{docs.route3.document_id}',
    )

    client.get('/documents/link/99999999', status=404)


def test_rewrite_all_unsafe(client, session, docs):  # noqa: F811
    url = f'https://www.camptocamp.org/routes/{docs.route2.document_id}'
    _write(session, docs.route1, f'`[r]({url})`')
    version = docs.route1.locales[0].version
    # an address in a code span only: said unsafe, no version
    answer = _rewrite(client, docs.route1.document_id).json
    assert (answer['rewritten'], answer['unsafe']) == (0, [docs.route1.locales[0].lang])
    session.expire_all()
    assert session.get(Document, docs.route1.document_id).locales[0].version == version


def test_document_link_title_and_prefix_of_one_lang(client, session, docs):  # noqa: F811
    route = docs.route1
    locale = route.locales[0]
    locale.title_prefix = 'Prefix ' + locale.lang
    session.flush()
    body = client.get(
        f'/documents/link/{route.document_id}?lang={locale.lang}', status=200
    ).json
    assert (body['title'], body['title_prefix']) == (locale.title, locale.title_prefix)


def test_bare_addresses_rewritten_with_titles(client, session, docs):  # noqa: F811
    # the route is written in English: the title of its lang, else another
    granier = docs.waypoint3
    next(lo for lo in granier.locales if lo.lang == 'fr').title = 'Le Granier'
    crolles = docs.waypoint1.document_id
    _write(
        session,
        docs.route1,
        f'Voir https://www.camptocamp.org/summits/{granier.document_id}/fr/x, '
        f'(www.camptocamp.org/waypoints/{crolles}) '
        'et https://www.camptocamp.org/routes/999999.',
    )

    entry = _list(client).json['documents'][0]
    assert {r['link'] for r in entry['rewrites']} == {
        f'waypoints/{granier.document_id}',
        f'waypoints/{crolles}',
    }

    assert _rewrite(client, docs.route1.document_id).json['rewritten'] == 2
    session.expire_all()
    text = session.get(Document, docs.route1.document_id).locales[0].description
    assert text == (
        f'Voir [[waypoints/{granier.document_id}|Mont Granier]], '
        f'([[waypoints/{crolles}|Dent de Crolles]]) '
        'et https://www.camptocamp.org/routes/999999.'
    )


def test_manual_addresses(client, session, docs):  # noqa: F811
    route = docs.route2.document_id
    site = 'https://www.camptocamp.org'
    _write(
        session,
        docs.route1,
        f'[ok]({site}/routes/{route}/fr/slug)\n\n'
        # markdown accepts spaces in the parentheses, not the rewrite
        f'[space]({site}/routes/{route}/fr/slug )\n\n'
        # an address glued to another one, another page of the site
        f'[glued]({site}/routes/{route}/fr/face-ehttp://)\n\n'
        f'[history]({site}/routes/{route}/history/fr).\n\n'
        f'[missing]({site}/routes/99999999)\n\n'
        # other hosts and pages: not documents
        '[forum](https://forum.camptocamp.org/t/topic/12) '
        '[v5](http://www.camptocamp.org/forums/viewtopic.php?pid=2199073)',
    )
    entry = _list(client).json['documents'][0]
    assert [r['link'] for r in entry['rewrites']] == [f'routes/{route}']
    assert [(m['address'], m['reason']) for m in entry['manual']] == [
        (f'{site}/routes/{route}/fr/slug', 'not_understood'),
        (f'{site}/routes/{route}/fr/face-ehttp://', 'not_understood'),
        (f'{site}/routes/{route}/history/fr', 'not_understood'),
        (f'{site}/routes/99999999', 'missing'),
    ]
    assert {(m['lang'], m['field']) for m in entry['manual']} == {
        (docs.route1.locales[0].lang, 'description')
    }


def test_manual_addresses_unsafe(client, session, docs):  # noqa: F811
    url = f'https://www.camptocamp.org/routes/{docs.route2.document_id}'
    # a link, and the same address in a code span: the text is left as it is
    _write(session, docs.route1, f'[r]({url}) `[c]({url})`')
    entry = _list(client).json['documents'][0]
    assert entry['unsafe'] == [docs.route1.locales[0].lang]
    assert [(m['address'], m['reason']) for m in entry['manual']] == [
        (url, 'unsafe'),
        (url, 'unsafe'),
    ]
