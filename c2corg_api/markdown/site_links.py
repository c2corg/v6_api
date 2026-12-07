"""Links to documents of the site written as addresses, rewritten [[type/id|...]].

A link `[label](https://www.camptocamp.org/routes/123/fr/slug#anchor)` leaves
the application when clicked (a full page load), shows the language of the
address, not the reader's, and keeps an old slug. Written
`[[routes/123#anchor|label]]`, it does not: this module finds such links in a
text and rewrites them.

Only the pages of documents: /<type>/<id>, then a lang and a slug, a final
slash, a query (dropped: the short links have none) and an anchor. Not the
other pages of the site (search, lists, history, edition...), nor an address
written alone (no label: see the bare addresses), nor raw HTML.
"""

import re

# the types of the pages of documents of the site, and those of v5 it
# redirects (/summits/12 to /waypoints/12): not other pages (/notadocument/12)
SITE_TYPES = (
    'areas',
    'articles',
    'books',
    'images',
    'maps',
    'outings',
    'profiles',
    'routes',
    'waypoints',
    'xreports',
    'huts',
    'parkings',
    'products',
    'sites',
    'summits',
    'users',
)

# [label](address), not an image ![label](address): the label without
# brackets nor line breaks, the address of a page of a document of the site
_SITE_LINK_RE = re.compile(
    r'(?<!!)\[(?P<label>[^\[\]\n]+)\]'
    r'\((?P<url>https?://(?:www\.|m\.)?camptocamp\.org/'
    r'(?P<type>' + '|'.join(SITE_TYPES) + r')/(?P<id>\d+)'
    r'(?:/[a-z]{2}(?:/[a-z0-9\-]+)?)?'
    r'/?'
    r'(?:\?[^\s#()]*)?'
    r'(?:#(?P<anchor>[a-z0-9\-_]+))?'
    r')\)',
    re.IGNORECASE,
)

# document ids are postgres integers
_MAX_DOCUMENT_ID = 2**31 - 1


def site_links(text):
    """Return the links to documents written as addresses in a text: (type, id)."""
    if not isinstance(text, str):
        return []
    return [
        (m.group('type').lower(), int(m.group('id')))
        for m in _SITE_LINK_RE.finditer(text)
        if int(m.group('id')) <= _MAX_DOCUMENT_ID
    ]


def rewrite_site_links(text, resolve):
    """Rewrite the links to documents written as addresses; (text, rewritten).

    `resolve(document_id)` gives the link of a document as `(type, id)`: its
    type as written in a [[type/id|label]] ("routes", "waypoints"...), and the
    document it leads to (the target of a merge); None for a document that
    does not exist (any more): such a link is left as it is.
    """
    rewritten = []

    def rewrite(m):
        document_id = int(m.group('id'))
        target = resolve(document_id) if document_id <= _MAX_DOCUMENT_ID else None
        if target is None:
            return m.group(0)
        link_type, target_id = target
        anchor = m.group('anchor')
        # the anchor of a [[...]] is lowercase (wikilinks.ANCHOR_RE)
        suffix = f'#{anchor}' if anchor and anchor == anchor.lower() else ''
        if anchor and not suffix:
            return m.group(0)
        rewritten.append((m.group('url'), f'{link_type}/{target_id}{suffix}'))
        return f'[[{link_type}/{target_id}{suffix}|{m.group("label")}]]'

    return _SITE_LINK_RE.sub(rewrite, text), rewritten
