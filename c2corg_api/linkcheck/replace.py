"""Replace the address of a link that moved by the new one, in the texts.

A moderator asks it for a link the checker saw redirected (moved, or
offsite but reviewed genuine): the link is checked again at once, and only
redirections to a page that answers are followed (not a home page, a login
page...), permanent ones only unless the moderator accepts a temporary one
(a 302 from blogspot.fr to blogspot.com...). The texts are then changed where the
address is written exactly so (see replace_in_text).

Not a link to a video (YouTube, Vimeo, Dailymotion): the texts link it by its
canonical address already (markdown.video.mark_videos), whatever they write.
"""

import re
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import and_, func, or_

from c2corg_api.linkcheck import classify as c
from c2corg_api.markdown.bare_urls import URL_PATTERN
from c2corg_api.markdown.video import HOSTS_RE as VIDEO_HOSTS_RE
from c2corg_api.models.link_check import (
    GENUINE,
    GONE,
    MOVED,
    OFFSITE,
    OK,
    TAKEN_OVER,
    LinkCheck,
)

# the characters that end an address in a text (see rel._URL_RE)
_END = r'\s<>"\'\[\]()|`'
# punctuation after an address: the end of a sentence, not of the address
_PUNCTUATION = '.,;:!?'
# an address that a text can hold: one the texts read whole, written alone,
# as <address> or as the target of a link (parentheses only in pairs, as
# https://fr.wikipedia.org/wiki/A_(b))
_WRITABLE_RE = re.compile(URL_PATTERN, re.IGNORECASE)

# why the address cannot be replaced (the error of the request, translated by the UI)
NOT_REDIRECTED = 'the link is not redirected any more'
TEMPORARY = 'the link is redirected temporarily only'
NOT_ANSWERING = 'the new address does not answer'
NOT_THE_PAGE = 'the new address is not the page any more'
UNUSABLE = 'the new address cannot be written in a text'
# (the view) the link leads elsewhere than the address the moderator saw
ELSEWHERE = 'the link now leads to another address'
NOT_ALLOWED = 'the site refuses the link checker'
NO_ROBOTS = 'the site does not answer, try later'
# (the view) the site took longer than the time given to a replacement
TOO_SLOW = 'the site answers too slowly, try later'


# the short addresses of Google kept as written: they lead to the page, and
# the long address (youtube.com/watch?...&feature=youtu.be, google.fr/maps/@...
# with share parameters) is no better in a text
KEPT_SHORT = ('youtu.be', 'goo.gl', 'maps.app.goo.gl')


def can_replace(check):
    """Whether a link may be replaced by the address it leads to (a LinkCheck)."""
    if not check.final_url or check.review in (GONE, TAKEN_OVER):
        return False
    if check.host in KEPT_SHORT or re.search(VIDEO_HOSTS_RE, check.host or ''):
        return False
    return check.status in (OK, MOVED) or (
        check.status == OFFSITE and check.review == GENUINE
    )


def replaceable():
    """Return the condition (SQL) of the links can_replace accepts."""
    # final_url is only kept when it differs from the address (checker.apply)
    review = func.coalesce(LinkCheck.review, '')
    return and_(
        LinkCheck.final_url.isnot(None),
        review.notin_((GONE, TAKEN_OVER)),
        LinkCheck.host.notin_(KEPT_SHORT),
        LinkCheck.host.op('!~')(VIDEO_HOSTS_RE),
        or_(
            LinkCheck.status.in_((OK, MOVED)),
            and_(LinkCheck.status == OFFSITE, review == GENUINE),
        ),
    )


def new_address(check, answer, temporary=False):
    """Return the address a link leads to now (fetch.Answer); raise ValueError."""
    # the reasons are the constants above; temporary: a temporary redirection
    # accepted (the moderator saw the new address and confirmed)
    if answer.error or answer.http_status is None:
        raise ValueError(NOT_ANSWERING)
    if answer.final_url == check.url:
        raise ValueError(NOT_REDIRECTED)
    if not answer.permanently_moved and not temporary:
        raise ValueError(TEMPORARY)
    if not 200 <= answer.http_status < 300:
        raise ValueError(NOT_ANSWERING)
    outcome = c.classify(check.url, answer, check.first_title)
    if outcome == OFFSITE and check.review == GENUINE:
        outcome = MOVED
    if outcome not in (OK, MOVED):
        raise ValueError(NOT_THE_PAGE)
    url = _with_fragment(answer.final_url, check.url)
    # written alone, a final punctuation mark ends the sentence, not the link
    if not _WRITABLE_RE.fullmatch(url) or url[-1] in _PUNCTUATION:
        raise ValueError(UNUSABLE)
    return url


def same_page(url, other):
    """Whether two addresses are the same page: http or https, www. or not."""
    # a trailing slash of the path ignored too (/a and /a/); an address that
    # cannot be read ('http://[') is no page
    try:
        return _page(url) == _page(other)
    except ValueError:
        return False


def _page(url):
    parts = urlsplit(url)
    host = parts.netloc.lower().removeprefix('www.')
    return host, parts.path.rstrip('/'), parts.query, parts.fragment


def _with_fragment(url, old):
    """Keep the #fragment of the old address (as browsers do after a redirection)."""
    parts = urlsplit(url)
    fragment = urlsplit(old).fragment
    if parts.fragment or not fragment:
        return url
    return urlunsplit(parts._replace(fragment=fragment))


def whole(old):
    """Return the pattern of an address written whole (regular expression)."""
    # not http://a.example/x in http://a.example/x/y nor http://a.example/x.html:
    # after the address, punctuation then the end of the address only
    return re.escape(old) + f'(?=[{_PUNCTUATION}]*(?:[{_END}]|$))'


def replace_in_text(text, old, new):
    """Replace an address in a text where it is written whole; (text, count)."""
    return re.subn(whole(old), lambda _: new, text)


# before an address: the target of a link [label](, of raw HTML or BBCode
_TARGET_BEFORE_RE = re.compile(r'(?:\]\(|href\s*=\s*["\']?|\[url=)$', re.IGNORECASE)
# before and after an address: the label of a link [... address ...](
_LABEL_BEFORE_RE = re.compile(r'\[[^\[\]\n]*$')
_LABEL_AFTER_RE = re.compile(r'^[^\[\]\n]*\]\(')
# before an address: a copy of the Wayback Machine (any capture) of which it
# is the end
_COPY_BEFORE_RE = re.compile(r'web\.archive\.org/web/\d+[a-z_]*/$', re.IGNORECASE)


def archive_in_text(text, old, copy):
    """Make a text link the archived copy of an address; (text, count)."""
    # The label stays: the target of a link becomes the copy; an address
    # written alone, or as <address>, becomes [address](copy), so that the
    # reader still sees what it was. An address in the label of a link is
    # text, left as it is; so is the end of a copy already written (this
    # one or another capture).
    alone = f'[{old}]({copy})'
    text, count = re.subn('<' + re.escape(old) + '>', lambda _: alone, text)

    def replace(match):
        nonlocal count
        before, after = text[: match.start()], text[match.end() :]
        if _COPY_BEFORE_RE.search(before):
            return match.group(0)
        if _TARGET_BEFORE_RE.search(before):
            count += 1
            return copy
        if _LABEL_BEFORE_RE.search(before) and _LABEL_AFTER_RE.search(after):
            return match.group(0)
        count += 1
        return alone

    return re.sub(whole(old), replace, text), count


def unarchive_in_text(text, copy, old):
    """Make a text link an address again instead of its copy; (text, count)."""
    # [address](copy) written for an address alone is the address alone again
    alone = re.escape(f'[{old}]({copy})')
    text, count = re.subn(alone, lambda _: old, text)
    text, more = replace_in_text(text, copy, old)
    return text, count + more
