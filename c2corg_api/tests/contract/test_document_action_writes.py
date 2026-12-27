import pytest

from c2corg_api.tests.contract import check_snapshot, contract

pytestmark = pytest.mark.usefixtures('documents')

MODERATOR_ACTIONS = [
    ('/documents/merge', 'documents_merge'),
    ('/documents/protect', 'documents_protect'),
    ('/documents/unprotect', 'documents_unprotect'),
    ('/documents/revert', 'documents_revert'),
    ('/versions/mask', 'versions_mask'),
    ('/versions/unmask', 'versions_unmask'),
]


def request_body(documents, path):
    waypoint = documents.ids['waypoints']
    if path == '/documents/merge':
        return {'source_document_id': waypoint, 'target_document_id': waypoint}
    if path in ('/documents/protect', '/documents/unprotect'):
        return {'document_id': waypoint}
    version = documents.history('waypoints')[0]
    return {'document_id': waypoint, 'lang': 'en', 'version_id': version}


@contract(*[('POST', path) for path, _ in MODERATOR_ACTIONS])
def test_reserved_to_the_moderators(browser, documents):
    for path, _ in MODERATOR_ACTIONS:
        response = browser.post(
            path,
            request_body(documents, path),
            user='contributor',
            status=403,
        )
        check_snapshot('document_action_not_moderator', response)


@contract(*[('POST', path) for path, _ in MODERATOR_ACTIONS])
def test_unknown_document(browser, documents):
    for path, name in MODERATOR_ACTIONS:
        body = request_body(documents, path)
        for key in ('document_id', 'source_document_id'):
            if key in body:
                body[key] = 9999999
        response = browser.post(path, body, user='moderator', status=400)
        check_snapshot(f'{name}_unknown', response)


@contract(('POST', '/documents/merge'))
def test_merge_into_itself(browser, documents):
    response = browser.post(
        '/documents/merge',
        request_body(documents, '/documents/merge'),
        user='moderator',
        status=400,
    )
    check_snapshot('documents_merge_itself', response)


@contract(('DELETE', '/documents/delete/{id}'))
def test_delete_unknown_document(browser):
    response = browser.request(
        'DELETE',
        '/documents/delete/9999999',
        {},
        user='moderator',
        status=404,
    )
    check_snapshot('documents_delete_unknown', response)


@contract(('DELETE', '/documents/delete/{id}/{lang}'))
def test_delete_locale_reserved_to_the_moderators(browser, documents):
    response = browser.request(
        'DELETE',
        f'/documents/delete/{documents.ids["waypoints"]}/en',
        {},
        user='contributor',
        status=403,
    )
    check_snapshot('documents_delete_locale_not_moderator', response)


DELETED_DOCUMENT_ROUTES = [
    ('GET', '/documents/deleted'),
    ('GET', '/documents/deleted/{id}'),
    ('POST', '/documents/deleted/{id}/restore'),
    ('POST', '/documents/merged/{id}/unmerge'),
    ('GET', '/images/orphans'),
    ('GET', '/images/broken-embeds'),
    ('GET', '/documents/broken-links'),
    ('GET', '/documents/site-addresses'),
    ('POST', '/documents/site-addresses/rewrite'),
    ('GET', '/images/duplicates'),
    ('POST', '/images/duplicates/dismiss'),
    ('GET', '/documents/external-links'),
    ('GET', '/documents/external-links/{id}'),
    ('POST', '/documents/external-links/review'),
    ('POST', '/documents/external-links/review-host'),
    ('POST', '/documents/external-links/recheck'),
    ('POST', '/documents/external-links/replace'),
    ('POST', '/documents/external-links/archive'),
    ('GET', '/documents/link-suggestions'),
    ('GET', '/documents/link-suggestions/{id}'),
    ('GET', '/documents/link-suggestions/stats'),
    ('POST', '/documents/link-suggestions/apply'),
    ('POST', '/documents/link-suggestions/dismiss'),
    ('POST', '/documents/link-suggestions/undo'),
    ('POST', '/documents/link-suggestions/name'),
    ('GET', '/documents/missing-access'),
    ('POST', '/documents/missing-access/dismiss'),
    ('POST', '/documents/missing-access/restore'),
]


@contract(*DELETED_DOCUMENT_ROUTES)
def test_deleted_documents_reserved_to_the_moderators(browser):
    for method, path in DELETED_DOCUMENT_ROUTES:
        url = path.replace('{id}', '1')
        if method == 'GET':
            response = browser.get(url, user='contributor', status=403)
        else:
            response = browser.post(url, {}, user='contributor', status=403)
        check_snapshot('document_action_not_moderator', response)


@contract(('GET', '/documents/deleted'))
def test_deleted_documents(browser):
    response = browser.get('/documents/deleted', user='moderator')
    check_snapshot('documents_deleted', response)


@contract(('GET', '/documents/delete/{id}/images'))
def test_images_of_deletion_unknown(browser):
    response = browser.get(
        '/documents/delete/9999999/images', user='moderator', status=404
    )
    check_snapshot('documents_delete_images_unknown', response)


@contract(('GET', '/images/orphans'))
def test_orphan_images(browser):
    response = browser.get('/images/orphans', user='moderator')
    check_snapshot('images_orphans', response)


@contract(('GET', '/images/broken-embeds'))
def test_broken_embeds(browser):
    response = browser.get('/images/broken-embeds', user='moderator')
    check_snapshot('images_broken_embeds', response)


@contract(('GET', '/documents/broken-links'))
def test_broken_links(browser):
    response = browser.get('/documents/broken-links', user='moderator')
    check_snapshot('documents_broken_links', response)


@contract(('GET', '/documents/external-links'))
def test_external_links(browser):
    response = browser.get('/documents/external-links', user='moderator')
    check_snapshot('documents_external_links', response)


@contract(('GET', '/documents/external-links/{id}'))
def test_document_external_links(browser):
    # a document without links to mark (or none)
    response = browser.get('/documents/external-links/9999999', user='moderator')
    check_snapshot('documents_external_links_document', response)


@contract(
    ('POST', '/documents/external-links/review'),
    ('POST', '/documents/external-links/recheck'),
)
def test_external_link_unknown(browser):
    for path in ('review', 'recheck'):
        response = browser.post(
            '/documents/external-links/' + path,
            {'url': 'http://unknown.example/'},
            user='moderator',
            status=400,
        )
        check_snapshot('documents_external_links_unknown_url', response)


@contract(('POST', '/documents/external-links/review-host'))
def test_external_host_unknown(browser):
    response = browser.post(
        '/documents/external-links/review-host',
        {'host': 'unknown.example', 'review': 'trusted'},
        user='moderator',
        status=400,
    )
    check_snapshot('documents_external_links_unknown_host', response)


@contract(('GET', '/documents/site-addresses'))
def test_site_addresses(browser):
    response = browser.get('/documents/site-addresses', user='moderator')
    check_snapshot('documents_site_addresses', response)


@contract(('POST', '/documents/site-addresses/rewrite'))
def test_site_addresses_rewrite_unknown(browser):
    response = browser.post(
        '/documents/site-addresses/rewrite',
        {'document_id': 9999999},
        user='moderator',
        status=400,
    )
    check_snapshot('documents_site_addresses_rewrite_unknown', response)


@contract(('GET', '/documents/link/{id}'))
def test_document_link_unknown(browser):
    response = browser.get('/documents/link/9999999', status=404)
    check_snapshot('documents_link_unknown', response)


@contract(('GET', '/images/duplicates'))
def test_duplicate_images(browser):
    response = browser.get('/images/duplicates', user='moderator')
    check_snapshot('images_duplicates', response)


@contract(('POST', '/images/duplicates/dismiss'))
def test_dismiss_duplicate_images_unknown(browser):
    response = browser.post(
        '/images/duplicates/dismiss',
        {'image_ids': [9999998, 9999999]},
        user='moderator',
        status=400,
    )
    check_snapshot('images_duplicates_dismiss_unknown', response)


@contract(('GET', '/documents/missing-access'))
def test_missing_accesses(browser):
    response = browser.get('/documents/missing-access', user='moderator')
    check_snapshot('documents_missing_access', response)


@contract(('GET', '/documents/access-suggestions'))
def test_access_suggestions(browser):
    url = '/documents/access-suggestions'
    response = browser.get(url + '?lon=5.71&lat=45.64', user='contributor')
    check_snapshot('documents_access_suggestions', response)
    response = browser.get(url, status=403)
    check_snapshot('documents_access_suggestions_anonymous', response)


@contract(('POST', '/documents/missing-access/dismiss'))
def test_dismiss_missing_access_unknown(browser):
    response = browser.post(
        '/documents/missing-access/dismiss',
        {'document_id': 9999999},
        user='moderator',
        status=400,
    )
    check_snapshot('documents_missing_access_dismiss_unknown', response)


@contract(('POST', '/images/rotate'))
def test_rotate_unknown_image(browser):
    response = browser.post(
        '/images/rotate', {'document_id': 9999999}, user='moderator', status=400
    )
    check_snapshot('images_rotate_unknown', response)


@contract(
    ('GET', '/documents/deleted/{id}'), ('POST', '/documents/deleted/{id}/restore')
)
def test_deleted_document_unknown(browser):
    url = '/documents/deleted/9999999'
    response = browser.get(url, user='moderator', status=404)
    check_snapshot('documents_deleted_unknown_get', response)
    response = browser.post(f'{url}/restore', {}, user='moderator', status=404)
    check_snapshot('documents_deleted_unknown_restore', response)


@contract(('POST', '/documents/merged/{id}/unmerge'))
def test_merge_unknown(browser):
    response = browser.post(
        '/documents/merged/9999999/unmerge', {}, user='moderator', status=404
    )
    check_snapshot('documents_merged_unknown_unmerge', response)
