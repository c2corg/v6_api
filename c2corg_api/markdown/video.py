"""The videos of YouTube, Vimeo and Dailymotion in the texts.

A video is written `[video]URL[/video]`, alone on its line (the old way, which
showed a player), or as any link: `[text](URL)`, a bare URL, raw HTML. All
show the same way, a link (see mark_videos):

    <a href="https://www.youtube.com/watch?v=ID&amp;t=90" c2c:role="video"
       c2c:provider="youtube" c2c:video-id="ID" c2c:start="90"
       c2c:form="embed">...</a>

The client shows it with its credit (title, author, site: models.video_check)
and plays it on a click only: no player is in the HTML, so nothing is asked of
the site of the video while a page is read (the privacy of the readers), and a
video of somebody else does not look like content of the site, under its
licence. c2c:form tells how it was written: `embed` for a [video] alone on its
line (the client may show a thumbnail), `link` for the others.

The address is the canonical one (see canonical): what the share buttons add
(si=, feature=, utm_*, fbclid...) says who shared it, from where: kept out.
"""

import html
import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree  # nosec

from markdown.blockprocessors import BlockProcessor
from markdown.extensions import Extension
from markdown.inlinepatterns import InlineProcessor

YOUTUBE = 'youtube'
VIMEO = 'vimeo'
DAILYMOTION = 'dailymotion'
PROVIDERS = (YOUTUBE, VIMEO, DAILYMOTION)

# the hosts of the videos, as external_links.host (lowercase, no port)
HOSTS_RE = (
    r'(^|\.)(youtube\.com|youtube-nocookie\.com|youtu\.be|vimeo\.com'
    r'|dailymotion\.com|dai\.ly)$'
)

FORM_EMBED = 'embed'
FORM_LINK = 'link'


@dataclass(frozen=True)
class VideoRef:
    """A video an address leads to, and where it starts (seconds, or None)."""

    provider: str
    # the id on its site; for an unlisted video of Vimeo, with its hash
    # (123456/abcdef)
    video_id: str
    start: int | None = None


_YOUTUBE_ID_RE = re.compile(r'^[A-Za-z0-9_-]{11}$')
_YOUTUBE_PATH_RE = re.compile(r'^/(?:shorts|live|embed|v)/([^/?#]+)')
# vimeo.com/123, /123/abcdef (unlisted), /channels/x/123, /groups/x/videos/123,
# /album/1/video/123, /showcase/1/video/123; player.vimeo.com/video/123
_VIMEO_PATH_RE = re.compile(
    r'^/(?:video/)?'
    r'(?:(?:channels/[^/]+|groups/[^/]+/videos|album/\d+/video|showcase/\d+/video)/)?'
    r'(\d+)(?:/([0-9a-f]{6,20}))?/?$'
)
_VIMEO_HASH_RE = re.compile(r'^[0-9a-f]{6,20}$')
_DAILYMOTION_PATH_RE = re.compile(r'^/(?:embed/)?video/([A-Za-z0-9]+)')
_DAILYMOTION_SHORT_RE = re.compile(r'^/([A-Za-z0-9]+)/?$')
# 90, 90s, 1m30s, 1h2m3s, 01:30
# at most 6 digits each: a longer number is no time (and int() refuses more
# than 4300 digits)
_TIME_RE = re.compile(r'^(?:(\d{1,6})h)?(?:(\d{1,6})m)?(?:(\d{1,6})s?)?$')
_CLOCK_RE = re.compile(r'^(?:(\d{1,6}):)?(\d{1,6}):(\d{1,6})$')
# the canonical address writes the start in seconds, read again with 6 digits
# at most: a later start (277 h) is no start, whatever its form
MAX_START = 999_999


def _seconds(value):
    """Return a start time written as 90, 90s, 1m30s or 1:30 in seconds, or None."""
    value = (value or '').strip().lower()
    if not value:
        return None
    if match := _CLOCK_RE.match(value):
        hours, minutes, seconds = (int(g or 0) for g in match.groups())
    elif (match := _TIME_RE.match(value)) and any(match.groups()):
        hours, minutes, seconds = (int(g or 0) for g in match.groups())
    else:
        return None
    total = hours * 3600 + minutes * 60 + seconds
    return total if 0 < total <= MAX_START else None


def _start(query, fragment, names):
    """Return the start time given by one of the parameters `names`, or None."""
    for name in names:
        if values := query.get(name):
            return _seconds(values[0])
    fragment_query = parse_qs(fragment)
    for name in names:
        if values := fragment_query.get(name):
            return _seconds(values[0])
    return None


def _host(parts):
    return (parts.hostname or '').lower().removeprefix('www.')


def parse(url):
    """Return the video an address leads to (VideoRef), or None."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme.lower() not in ('http', 'https'):
        return None
    host = _host(parts)
    query = parse_qs(parts.query)
    if host == 'youtu.be':
        video_id = parts.path.strip('/').split('/')[0]
    elif host in ('youtube.com', 'youtube-nocookie.com') or host.endswith(
        '.youtube.com'
    ):
        if parts.path.rstrip('/') == '/watch':
            video_id = (query.get('v') or [''])[0]
        elif match := _YOUTUBE_PATH_RE.match(parts.path):
            video_id = match.group(1)
        else:
            return None
    elif host in ('vimeo.com', 'player.vimeo.com'):
        match = _VIMEO_PATH_RE.match(parts.path)
        if not match:
            return None
        video_id, private_hash = match.groups()
        private_hash = private_hash or (query.get('h') or [''])[0]
        if private_hash and _VIMEO_HASH_RE.match(private_hash):
            video_id = f'{video_id}/{private_hash}'
        start = _start(query, parts.fragment, ('t',))
        return VideoRef(VIMEO, video_id, start)
    elif host == 'dailymotion.com' or host.endswith('.dailymotion.com'):
        match = _DAILYMOTION_PATH_RE.match(parts.path)
        if not match:
            return None
        start = _start(query, parts.fragment, ('start',))
        return VideoRef(DAILYMOTION, match.group(1), start)
    elif host == 'dai.ly':
        match = _DAILYMOTION_SHORT_RE.match(parts.path)
        if not match:
            return None
        start = _start(query, parts.fragment, ('start',))
        return VideoRef(DAILYMOTION, match.group(1), start)
    else:
        return None
    if not _YOUTUBE_ID_RE.match(video_id):
        return None
    start = _start(query, parts.fragment, ('t', 'start', 'time_continue'))
    return VideoRef(YOUTUBE, video_id, start)


def canonical(ref):
    """Return the address of a video, without anything but where it starts."""
    # what the share buttons add (si=, feature=, utm_*, fbclid...) says who
    # shared it, from where: kept out of the links of the site
    if ref.provider == YOUTUBE:
        start = f'&t={ref.start}' if ref.start else ''
        return f'https://www.youtube.com/watch?v={ref.video_id}{start}'
    if ref.provider == VIMEO:
        start = f'#t={ref.start}s' if ref.start else ''
        return f'https://vimeo.com/{ref.video_id}{start}'
    start = f'?start={ref.start}' if ref.start else ''
    return f'https://www.dailymotion.com/video/{ref.video_id}{start}'


# [video]URL[/video]: the address, up to a space or a bracket
_TAG = r'\[video\]([^\s\[\]<>"]+)\[/video\]'


def _link(url, form=None, form_attribute=None):
    """Return the link of a video (an <a>), or None for another address."""
    ref = parse(url)
    if ref is None:
        return None
    address = canonical(ref)
    link = ElementTree.Element('a')
    link.set('href', address)
    if form and form_attribute:
        link.set(form_attribute, form)
    link.text = address
    return link


class C2CVideoExtension(Extension):
    def __init__(self, *args, **kwargs):
        self._form_attribute = kwargs.pop('form_secret_attribute')
        super().__init__(*args, **kwargs)

    def extendMarkdown(self, md):  # noqa: N802
        md.parser.blockprocessors.register(
            C2CVideoBlock(md.parser, self._form_attribute), 'C2CVideoBlock', 14
        )
        # in the middle of a line: a link, the tags dropped
        md.inlinePatterns.register(C2CVideoInline(_TAG, md), 'c2c_video', 175)


class C2CVideoBlock(BlockProcessor):
    """A [video] alone on its line: a paragraph of its own, form embed."""

    # with text after it on its line: a link in its sentence (C2CVideoInline)
    RE = re.compile(r'(^|\n)' + _TAG + r'[ \t]*(?=\n|$)')

    def __init__(self, parser, form_attribute):
        super().__init__(parser=parser)
        self._form_attribute = form_attribute

    def _match(self, block):
        for match in self.RE.finditer(block):
            if parse(match.group(2)):
                return match
        return None

    def test(self, parent, block):
        return self._match(block) is not None

    def run(self, parent, blocks):
        block = blocks.pop(0)
        m = self._match(block)

        before = block[: m.start()]
        self.parser.parseBlocks(parent, [before])

        paragraph = ElementTree.SubElement(parent, 'p')
        paragraph.append(_link(m.group(2), FORM_EMBED, self._form_attribute))

        after = block[m.end() :]
        self.parser.parseBlocks(parent, [after])


class C2CVideoInline(InlineProcessor):
    """A [video] in the middle of a line: a link, form link."""

    def handleMatch(self, m, data):  # noqa: N802
        link = _link(m.group(1))
        if link is None:
            return None, None, None
        return link, m.start(0), m.end(0)


# a link of the cleaned HTML, its attributes and its content
_LINK_RE = re.compile(r'<a\s((?:[^>"]|"[^"]*")*)>(.*?)</a>', re.IGNORECASE | re.DOTALL)
# an attribute of the cleaned HTML (its value is quoted)
_ATTRIBUTE_RE = re.compile(r'([^\s=]+)(?:="([^"]*)")?')


def mark_videos(cleaned_html, form_attribute):
    """Make the links of the cleaned HTML to a video links of a video.

    Their address becomes the canonical one (its text too, when it was the
    address), with c2c:role="video", c2c:provider, c2c:video-id, c2c:start
    and c2c:form. After the cleaner: what a text writes as c2c:provider,
    c2c:video-id, c2c:start or c2c:form is removed by it, and a c2c:role
    "video" on a link to another page here.
    """

    def mark(match):
        attributes = dict(
            (name, value) for name, value in _ATTRIBUTE_RE.findall(match.group(1))
        )
        content = match.group(2)
        form = attributes.pop(form_attribute, None)
        ref = parse(html.unescape(attributes.get('href', '')))
        if ref is None:
            if attributes.get('c2c:role') != 'video' and form is None:
                return match.group(0)
            attributes.pop('c2c:role', None)
            return _tag(attributes, content)
        written = html.unescape(attributes['href'])
        address = canonical(ref)
        attributes['href'] = html.escape(address)
        label = ' '.join(html.unescape(content).split())
        if label in (written, written.split('://', 1)[-1]):
            content = html.escape(address, quote=False)
        attributes['c2c:role'] = 'video'
        attributes['c2c:provider'] = ref.provider
        attributes['c2c:video-id'] = html.escape(ref.video_id)
        if ref.start:
            attributes['c2c:start'] = str(ref.start)
        attributes['c2c:form'] = FORM_EMBED if form == FORM_EMBED else FORM_LINK
        return _tag(attributes, content)

    return _LINK_RE.sub(mark, cleaned_html)


def _tag(attributes, content):
    written = ' '.join(f'{name}="{value}"' for name, value in attributes.items())
    return f'<a {written}>{content}</a>'


def makeExtension(*args, **kwargs):  # noqa: N802
    return C2CVideoExtension(*args, **kwargs)
