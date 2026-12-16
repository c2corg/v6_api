"""Labels of links that are the address of another site than the link.

[http://example.com](http://example.fr): a label written as the address of a
site (a whole address, a real public suffix) leads elsewhere than the label
says. Either a link half updated (the address changed, not its label) or a
deceptive one (spam showing a known site). Not counted as another site: the
same name under another suffix (blogspot.fr, blogspot.com), a subdomain
(www2.on-ice.it for On-Ice.it), a site hosted under its name
(treketvoyages.wordpress.com for treketvoyages.com), the archived copy of
the address the label says (Wayback Machine).
"""

import re
from urllib.parse import urlsplit

from c2corg_api.linkcheck.classify import _extract
from c2corg_api.linkcheck.wayback import COPY_RE

# a label that is a whole address: a host, then maybe a path (no space)
_ADDRESS_LABEL_RE = re.compile(
    r'^(?:[a-z][a-z0-9+.-]*://)?([a-z0-9-]+(?:\.[a-z0-9-]+)+)\.?(?:[/:?#]\S*)?$',
    re.IGNORECASE,
)


def _label_host(label):
    """Return the host a label written as an address names, else None."""
    match = _ADDRESS_LABEL_RE.match(label.strip())
    if not match:
        return None
    host = match.group(1).lower()
    # a real public suffix: no names with a dot (G.Abert), no files (topo.pdf)
    if not _extract(host).suffix:
        return None
    return host


def _url_host(url):
    """Return the host of a link (of the address archived for a copy)."""
    copy = COPY_RE.match(url)
    if copy:
        url = copy.group(2)
    try:
        return (urlsplit(url).hostname or '').lower()
    except ValueError:
        # a malformed address (an archived one: https://[broken): no host
        return ''


def _same_site(label_host, url_host):
    # the name of either site is a part of the host of the other one
    label_name = _extract(label_host).domain
    url_name = _extract(url_host).domain
    return label_name in url_host.split('.') or url_name in label_host.split('.')


def is_other_site_label(label, url):
    """Tell whether a label is the address of another site than its link."""
    if not label:
        return False
    label_host = _label_host(label)
    if label_host is None:
        return False
    url_host = _url_host(url)
    if not url_host:
        return False
    return not _same_site(label_host, url_host)
