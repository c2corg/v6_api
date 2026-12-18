"""Links for the addresses written alone in a text (bare URLs).

`See https://example.com/topo.` or `www.example.com`: a link, as readers
expect. It is then a link as any other: tracked, checked, given a rel (see
_mark_external_links and views.markdown.update_text_references), and a full
address of a document of the site is a document link (wikilinks.C2CLinkCollector
runs after). An address without a scheme (www.) leads to https://.

Not in a link (its label), in code, nor in raw HTML (stashed by the parser:
not in the tree).

The addresses are linked once the inline patterns ran (the links written are
built then), but an address is kept from them before: the underscores of
`File:Cervino_-_Cresta_del_Leone_-_panoramio.jpg` are not an emphasis.
"""

import re
from functools import partial
from xml.etree import ElementTree  # nosec

from markdown.extensions import Extension
from markdown.inlinepatterns import InlineProcessor
from markdown.treeprocessors import Treeprocessor
from markdown.util import INLINE_PLACEHOLDER_RE, AtomicString

# the characters that end an address, as linkcheck.rel._URL_RE and
# linkcheck.replace._END (parentheses included: a markdown link cannot hold
# them either), and the placeholders of the parser (\x02...\x03: an escaped
# character, inline raw HTML)
_END = '\\s<>"\'\\[\\]()|`\x02\x03'

# an address: parentheses only in pairs, two levels deep
# (https://fr.wikipedia.org/wiki/A_(b), https://example.com/a(b(c))), so that
# `(see https://example.com)` ends before the parenthesis
_PAIR = rf'\((?:[^{_END}]|\([^{_END}]*\))*\)'
URL_PATTERN = rf'(?:https?://|www\.)(?:[^{_END}]|{_PAIR})+'

# not in the middle of a word, an email address (a@www.example.com), a path
# or another address, nor a value (the old [url=https://...]label[/url])
BARE_URL_RE = re.compile(rf'(?<![\w@./:=\-]){URL_PATTERN}', re.IGNORECASE)

# punctuation after an address: the end of a sentence, not of the address
# (as linkcheck.rel.text_urls)
_PUNCTUATION = '.,;:!?'

# an address with a host: not http:// alone, nor www. or www.example alone
_HOST_RE = re.compile(r'https?://[^/?#]*\w|www\.[^/?#.]+\.\w', re.IGNORECASE)

# the elements whose text is not linked (their tail is), in the tree or
# written in raw HTML
_SKIPPED = frozenset({'a', 'code', 'pre'})

# a placeholder of inline raw HTML (markdown.util.HTML_PLACEHOLDER): its tags
# are stashed one by one, the text between them is in the tree
_RAW_HTML_RE = re.compile('\x02wzxhzdk:(\\d+)\x03')
# the name of a tag of raw HTML, after its `<`
_RAW_TAG_NAME_RE = re.compile(r'(/?)([a-z][\w:-]*)', re.IGNORECASE)
# a stashed ampersand (&amp;, &#38;): a character of the text, of an address
# too (https://example.com/?a=1&amp;b=2)
_AMPERSANDS = frozenset({'&amp;', '&#38;', '&#x26;', '&#X26;'})
# what stands for a stashed ampersand while the addresses are found: a
# character of an address (not in _END), never in a text of the tree
_AMPERSAND = '\x01'

# a scheme-less address with a user part: the end of an email address
# (alice+www.example.com@example.org), not an address
_USER_PART_RE = re.compile(r'www\.[^/?#]*@', re.IGNORECASE)


# an address, as the inline patterns see it: an ampersand written &amp; is
# stashed already (entity, 80), as any inline raw HTML, behind a placeholder
# of the inline patterns (markdown.util.INLINE_PLACEHOLDER); an ampersand is
# kept in the address (BareUrlTreeprocessor finds the address again with it)
# (InlineProcessor compiles it without IGNORECASE); in parentheses too, as
# _PAIR (https://example.com/a(b&amp;c))
_INLINE_CHARACTER = rf'[^{_END}]|{INLINE_PLACEHOLDER_RE.pattern}'
_INLINE_PAIR = rf'\((?:{_INLINE_CHARACTER}|\((?:{_INLINE_CHARACTER})*\))*\)'
_INLINE_URL_RE = (
    rf'(?i:(?<![\w@./:=\-])(?:https?://|www\.)'
    rf'(?:{_INLINE_CHARACTER}|{_INLINE_PAIR})+)'
)


def bare_url_href(address):
    """Return the link of an address written alone (www. leads to https://)."""
    if address[:4].lower() == 'www.':
        return 'https://' + address
    return address


def _links(text):
    """Return the text cut at its addresses: [text, <a>, text, <a>, text...]."""
    pieces = []
    start = 0
    for match in BARE_URL_RE.finditer(text):
        address = match.group(0).rstrip(_PUNCTUATION)
        if not _HOST_RE.match(address) or _USER_PART_RE.match(address):
            continue
        link = ElementTree.Element('a')
        link.set('href', bare_url_href(address))
        link.text = AtomicString(address)
        pieces += [text[start : match.start()], link]
        start = match.start() + len(address)
    return [*pieces, text[start:]]


def _raw_tags(raw):
    """Yield (closing, name) for the tags of raw HTML, but self-closing ones."""
    # read once, in linear time: a tag written in a comment (`<!-- <code>
    # -->`) or in an attribute of another (`<span title="<code>">`) is not
    # one; an unclosed comment, quote or tag ends the reading
    index = raw.find('<')
    while index != -1:
        if raw.startswith('<!--', index):
            end = raw.find('-->', index + 4)
            if end == -1:
                return
            index = raw.find('<', end + 3)
            continue
        name = _RAW_TAG_NAME_RE.match(raw, index + 1)
        if name is None:
            index = raw.find('<', index + 1)
            continue
        position = name.end()
        while position < len(raw) and raw[position] != '>':
            if raw[position] in '"\'':
                position = raw.find(raw[position], position + 1)
                if position == -1:
                    return
            position += 1
        if position == len(raw):
            return
        if not raw[name.end() : position].rstrip().endswith('/'):
            yield bool(name.group(1)), name.group(2).lower()
        index = raw.find('<', position + 1)


def _restored(pieces, ampersands):
    """Return the pieces with their stashed ampersands back, in order."""
    # in a text, the stashed ampersand again; in an address, the character
    stashed = iter(ampersands)
    restored = []
    for piece in pieces:
        if isinstance(piece, str):
            piece = re.sub(_AMPERSAND, lambda _: next(stashed), piece)
        else:
            for _ in range(piece.text.count(_AMPERSAND)):
                next(stashed)
            piece.set('href', piece.get('href').replace(_AMPERSAND, '&'))
            piece.text = AtomicString(piece.text.replace(_AMPERSAND, '&'))
        restored.append(piece)
    return restored


class BareUrlInlineProcessor(InlineProcessor):
    """Keep an address written alone from the inline patterns after this one."""

    # its text is given back as it is, out of reach of the emphasis; it is
    # linked by BareUrlTreeprocessor

    def handleMatch(self, m, data):  # noqa: N802
        address = m.group(0)
        # up to a placeholder that is not an ampersand (inline raw HTML, a
        # node of another pattern), as BareUrlTreeprocessor
        stashed = self.md.treeprocessors['inline'].stashed_nodes
        for placeholder in INLINE_PLACEHOLDER_RE.finditer(address):
            if not self._ampersand(stashed.get(placeholder.group(1))):
                address = address[: placeholder.start()]
                break
        # the end of a sentence, or of an emphasis around the address
        # (**https://example.com**): its delimiters are left to it
        address = address.rstrip(_PUNCTUATION + '*_')
        if not _HOST_RE.match(address) or _USER_PART_RE.match(address):
            return None, None, None
        end = m.start(0) + len(address)
        # the ampersands as the stash of raw HTML has them, for
        # BareUrlTreeprocessor (a placeholder in a text given back is not
        # replaced)
        address = INLINE_PLACEHOLDER_RE.sub(
            lambda placeholder: stashed[placeholder.group(1)], address
        )
        return address, m.start(0), end

    def _ampersand(self, node):
        """Tell whether a stashed node is an ampersand (&amp;) of the text."""
        raw = isinstance(node, str) and _RAW_HTML_RE.fullmatch(node)
        if not raw:
            return False
        stashed = self.md.htmlStash.rawHtmlBlocks[int(raw.group(1))]
        return isinstance(stashed, str) and stashed in _AMPERSANDS


class BareUrlTreeprocessor(Treeprocessor):
    def run(self, root):
        # the texts in the order of the document: a raw <a> opened in one is
        # closed in a later one
        slots = []
        self._slots(root, slots)
        depth = 0
        for parent, child in slots:
            text = parent.text if child is None else child.tail
            if not text or isinstance(text, AtomicString):
                continue
            # an ampersand written &amp; is stashed: a character for the
            # addresses, so that one holding it is whole; the text around
            # keeps it stashed (`&amp;copy;` is not an entity)
            ampersands = []
            text = _RAW_HTML_RE.sub(partial(self._ampersand, ampersands), text)
            pieces = ['']
            # the text between the raw HTML tags, linked out of a raw <a>...
            for index, part in enumerate(_RAW_HTML_RE.split(text)):
                if index % 2:
                    raw = self.md.htmlStash.rawHtmlBlocks[int(part)]
                    depth = self._depth(depth, raw)
                    pieces[-1] += f'\x02wzxhzdk:{part}\x03'
                    continue
                cut = _links(part) if depth == 0 else [part]
                pieces[-1] += cut[0]
                pieces += cut[1:]
            if len(pieces) > 1:
                self._replace(parent, child, _restored(pieces, ampersands))

    def _slots(self, element, slots):
        """Append the texts of an element to slots, in the order of the document."""
        # (element, None): its text; (element, child): the text after a child
        slots.append((element, None))
        for child in element:
            if child.tag not in _SKIPPED:
                self._slots(child, slots)
            slots.append((element, child))

    def _ampersand(self, ampersands, match):
        raw = self.md.htmlStash.rawHtmlBlocks[int(match.group(1))]
        if isinstance(raw, str) and raw in _AMPERSANDS:
            ampersands.append(match.group(0))
            return _AMPERSAND
        return match.group(0)

    @staticmethod
    def _depth(depth, raw):
        """Return how deep in raw <a>, <code>, <pre> after a piece of raw HTML."""
        # inline raw HTML is stashed one tag at a time, a block whole: a
        # complete <pre>...</pre> leaves the depth as it was
        if not isinstance(raw, str):
            return depth
        for closing, name in _raw_tags(raw):
            if name in _SKIPPED:
                depth = max(0, depth - 1) if closing else depth + 1
        return depth

    @staticmethod
    def _replace(parent, child, pieces):
        """Put [text, <a>, text, <a>, text...] in place of a text of parent."""
        if child is None:
            parent.text = pieces[0]
            index = 0
        else:
            child.tail = pieces[0]
            index = list(parent).index(child) + 1
        for offset, (link, tail) in enumerate(
            zip(pieces[1::2], pieces[2::2], strict=True)
        ):
            link.tail = tail
            parent.insert(index + offset, link)


class C2CBareUrlExtension(Extension):
    def extendMarkdown(self, md):  # noqa: N802
        # before the emphasis (60, 70) and the emojis (72), after the entities
        # (80) and the raw HTML (90), the links written (160) and the code (190)
        md.inlinePatterns.register(
            BareUrlInlineProcessor(_INLINE_URL_RE, md), 'c2c_bare_urls', 78
        )
        # after the inline patterns (20: the links written are built), before
        # the collector of the links of the site (1)
        md.treeprocessors.register(BareUrlTreeprocessor(md), 'c2c_bare_urls', 5)


def makeExtension(*args, **kwargs):  # noqa: N802
    return C2CBareUrlExtension(*args, **kwargs)
