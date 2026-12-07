"""Links for the addresses written alone in a text (bare URLs).

`See https://example.com/topo.` or `www.example.com`: a link, as readers
expect. It is then a link as any other: tracked, checked, given a rel (see
_mark_external_links and views.markdown.update_text_references), and a full
address of a document of the site is a document link (wikilinks.C2CLinkCollector
runs after). An address without a scheme (www.) leads to https://.

Not in a link (its label), in code, nor in raw HTML (stashed by the parser:
not in the tree).
"""

import re
from xml.etree import ElementTree  # nosec

from markdown.extensions import Extension
from markdown.treeprocessors import Treeprocessor
from markdown.util import AtomicString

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
# the tag a stashed piece of raw HTML is: its name only (not a tag written in
# its attributes, nor in a comment: `<!-- <code> -->` opens nothing)
_RAW_TAG_RE = re.compile(r'<(/?)(a|code|pre)\b', re.IGNORECASE)
# a stashed ampersand (&amp;, &#38;): a character of the text, of an address
# too (https://example.com/?a=1&amp;b=2)
_AMPERSANDS = frozenset({'&amp;', '&#38;', '&#x26;', '&#X26;'})

# a scheme-less address with a user part: the end of an email address
# (alice+www.example.com@example.org), not an address
_USER_PART_RE = re.compile(r'www\.[^/?#]*@', re.IGNORECASE)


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
            # an ampersand written &amp; is stashed: put back as a character
            # (written &amp; again), so that an address holding one is whole
            text = _RAW_HTML_RE.sub(self._ampersand, text)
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
                self._replace(parent, child, pieces)

    def _slots(self, element, slots):
        """Append the texts of an element to slots, in the order of the document."""
        # (element, None): its text; (element, child): the text after a child
        slots.append((element, None))
        for child in element:
            if child.tag not in _SKIPPED:
                self._slots(child, slots)
            slots.append((element, child))

    def _ampersand(self, match):
        raw = self.md.htmlStash.rawHtmlBlocks[int(match.group(1))]
        return '&' if isinstance(raw, str) and raw in _AMPERSANDS else match.group(0)

    @staticmethod
    def _depth(depth, raw):
        """Return how deep in raw <a>, <code>, <pre> after a piece of raw HTML."""
        # inline raw HTML is stashed one tag at a time
        match = _RAW_TAG_RE.match(raw.strip()) if isinstance(raw, str) else None
        if match is None or raw.rstrip().endswith('/>'):
            return depth
        return max(0, depth - 1) if match.group(1) else depth + 1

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
        # after the inline patterns (20: the links written are built), before
        # the collector of the links of the site (1)
        md.treeprocessors.register(BareUrlTreeprocessor(md), 'c2c_bare_urls', 5)


def makeExtension(*args, **kwargs):  # noqa: N802
    return C2CBareUrlExtension(*args, **kwargs)
