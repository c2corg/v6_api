"""Links to documents of the site written as addresses, rewritten [[type/id|...]].

A link `[label](https://www.camptocamp.org/routes/123/fr/slug#anchor)` leaves
the application when clicked (a full page load), shows the language of the
address, not the reader's, and keeps an old slug. Written
`[[routes/123#anchor|label]]`, it does not: this module finds such links in a
text and rewrites them.

Only the pages of documents: /<type>/<id>, then a lang and a slug, a final
slash, a query (dropped: the short links have none) and an anchor. Not the
other pages of the site (search, lists, history, edition...), nor raw HTML.

An address written alone (`https://www.camptocamp.org/routes/123/fr/slug`,
`www.camptocamp.org/...`, `<https://...>`), which the text shows as a link
(markdown.bare_urls), has no label: it gets the title of the document, frozen
when rewritten (`[[routes/123|Mont Blanc : Arête des Bosses]]`).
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

# the same address written alone, as markdown.bare_urls links it (http(s) or
# www.), or between < and >: not in a word, a path, a link written
# [label](address) nor a value; then the end of the address (punctuation
# ends a sentence), or the closing >
_END = '\\s<>"\'\\[\\]()|`'
_BARE_SITE_LINK_RE = re.compile(
    r'(?<![\w@./:=\-\[<"\'!])(?<!\]\()'
    r'(?P<open><)?'
    r'(?P<url>(?:https?://(?:www\.|m\.)?|www\.)camptocamp\.org/'
    r'(?P<type>' + '|'.join(SITE_TYPES) + r')/(?P<id>\d+)'
    r'(?:/[a-z]{2}(?:/[a-z0-9\-]+)?)?'
    r'/?'
    r'(?:\?[^\s#()<>\[\]"\'|`]*?)?'
    r'(?:#(?P<anchor>[a-z0-9\-_]+))?'
    r')'
    rf'(?(open)>|(?=[.,;:!?]*(?:[{_END}]|$)))',
    re.IGNORECASE,
)

# document ids are postgres integers
_MAX_DOCUMENT_ID = 2**31 - 1


def site_links(text):
    """Return the links to documents written as addresses in a text: (type, id)."""
    # with a label, then written alone
    if not isinstance(text, str):
        return []
    return [
        (m.group('type').lower(), int(m.group('id')))
        for regex in (_SITE_LINK_RE, _BARE_SITE_LINK_RE)
        for m in regex.finditer(text)
        if int(m.group('id')) <= _MAX_DOCUMENT_ID
    ]


def _label(title):
    """Return a title as the label of a [[...|label]]: no bracket, one line."""
    # as the UI writes it (site-links.ts wikilink)
    return ' '.join((title or '').replace('[', '').replace(']', '').split())


def rewrite_site_links(text, resolve, title=None):
    """Rewrite the links to documents written as addresses; (text, rewritten).

    `resolve(document_id)` gives the link of a document as `(type, id)`: its
    type as written in a [[type/id|label]] ("routes", "waypoints"...), and the
    document it leads to (the target of a merge); None for a document that
    does not exist (any more): such a link is left as it is.
    `title(document_id)` gives the title of a document (of the lang of the
    text) for an address written alone; without it, or with no title, such
    an address is left as it is.
    rewritten: [(address, link, (type, id) as written)].
    """
    rewritten = []

    def target(m):
        """Return the link written for a match, or None (left as it is)."""
        document_id = int(m.group('id'))
        resolved = resolve(document_id) if document_id <= _MAX_DOCUMENT_ID else None
        if resolved is None:
            return None
        link_type, target_id = resolved
        anchor = m.group('anchor')
        # the anchor of a [[...]] is lowercase (wikilinks.ANCHOR_RE)
        if anchor and anchor != anchor.lower():
            return None
        suffix = f'#{anchor}' if anchor else ''
        return f'{link_type}/{target_id}{suffix}', target_id

    def written(m):
        return (m.group('type').lower(), int(m.group('id')))

    def rewrite(m):
        found = target(m)
        if found is None:
            return m.group(0)
        link, _ = found
        rewritten.append((m.group('url'), link, written(m)))
        return f'[[{link}|{m.group("label")}]]'

    def rewrite_bare(m):
        found = target(m) if title else None
        if found is None:
            return m.group(0)
        link, target_id = found
        label = _label(title(target_id))
        if not label:
            return m.group(0)
        rewritten.append((m.group('url'), link, written(m)))
        return f'[[{link}|{label}]]'

    text = _SITE_LINK_RE.sub(rewrite, text)
    return _BARE_SITE_LINK_RE.sub(rewrite_bare, text), rewritten
