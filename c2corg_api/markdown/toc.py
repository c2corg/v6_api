"""Table of Contents extension for Python-Markdown.

See <https://pythonhosted.org/Markdown/extensions/toc.html>
for documentation.

Oringinal code Copyright 2008 [Jack Miller](http://codezen.org)

All changes Copyright 2008-2014 The Python Markdown Project

License: [BSD](http://www.opensource.org/licenses/bsd-license.php)

Modified for C2C : remove title emphasis, toc HTML class. Add c2c:role
"""

import re

from markdown.extensions.toc import (
    AtomicString,
    TocExtension,
    TocTreeprocessor,
    html,
    nest_toc_tokens,
    unescape,
    unique,
)
from markdown.util import HTML_PLACEHOLDER_RE, code_escape


def stashed_html_to_text(text, md, strip_entities=True):
    """Extract raw HTML from stash, reduce to plain text and swap with placeholder."""
    # copy of markdown 3.11's helper, deprecated there: its replacements
    # (render_inner_html, strip_tags) give other ids to the headers holding
    # inline markup, and would break the links to them

    def _html_sub(m):
        """Substitute raw html with plain text."""
        try:
            raw = md.htmlStash.rawHtmlBlocks[int(m.group(1))]
        except IndexError, TypeError:  # pragma: no cover
            return m.group(0)
        # Strip out tags and/or entities - leaving text
        res = re.sub(r'(<[^>]+>)', '', raw)
        if strip_entities:
            res = re.sub(r'(&[\#a-zA-Z0-9]+;)', '', res)
        return res

    return HTML_PLACEHOLDER_RE.sub(_html_sub, text)


def not_emphasis(elt):
    return elt.attrib.get('c2c:role') != 'header-emphasis'


def get_name(el):
    """Get title name."""
    result = []
    for item in el.iter():
        if not_emphasis(item):
            text = item.text
            if isinstance(text, AtomicString):
                result.append(html.unescape(text))
            elif text:
                result.append(text)

    return ''.join(result).strip()


class C2CTocTreeprocessor(TocTreeprocessor):
    # ## c2c comment
    #
    # we have to handle two use case:
    #
    # 1. do not add emphasis in ids
    # 2. add a c2c:role attribute, and remove class attribute
    #
    # The TOC extension dos not allow such customization, so we have to hack
    #
    # One solution could have been to copy paste the entire toc extension, and
    # modify what needed. But we would have missed any evolution (or at a
    # higher cost).
    #
    # The solution here is to inherit from base TocTreeprocessor and overwrite
    # run() method. There is two modifications:
    #
    # 1. use a custom get_name() function that filters out emphasis
    # 2. add `div.attrib["c2c:role"] = "toc"` and class deletion

    def run(self, doc):
        # Get a list of id attributes
        used_ids = set()
        for el in doc.iter():
            if 'id' in el.attrib:
                used_ids.add(el.attrib['id'])
        # the suffixes already taken per id: many headers with the same title
        # would otherwise try _1, _2... again for each one
        id_counters = {}

        toc_tokens = []
        for el in doc.iter():
            if isinstance(el.tag, str) and self.header_rgx.match(el.tag):
                self.set_level(el)
                text = get_name(el)

                # Do not override pre-existing ids
                if 'id' not in el.attrib:
                    innertext = unescape(stashed_html_to_text(text, self.md))
                    el.attrib['id'] = unique(
                        self.slugify(innertext, self.sep), used_ids, id_counters
                    )

                if (
                    int(el.tag[-1]) >= self.toc_top
                    and int(el.tag[-1]) <= self.toc_bottom
                ):
                    toc_tokens.append(
                        {
                            'level': int(el.tag[-1]),
                            'id': el.attrib['id'],
                            'name': unescape(
                                stashed_html_to_text(
                                    code_escape(el.attrib.get('data-toc-label', text)),
                                    self.md,
                                    strip_entities=False,
                                )
                            ),
                        }
                    )

                # Remove the data-toc-label attribute as it is no longer needed
                if 'data-toc-label' in el.attrib:
                    del el.attrib['data-toc-label']

                if self.use_anchors:
                    self.add_anchor(el, el.attrib['id'])
                if self.use_permalinks not in [False, None]:
                    self.add_permalink(el, el.attrib['id'])

        toc_tokens = nest_toc_tokens(toc_tokens)
        div = self.build_toc_div(toc_tokens)
        div.attrib['c2c:role'] = 'toc'
        del div.attrib['class']

        if self.marker:
            self.replace_marker(doc, div)

        # serialize and attach to markdown instance.
        toc = self.md.serializer(div)
        for pp in self.md.postprocessors:
            toc = pp.run(toc)
        self.md.toc_tokens = toc_tokens
        self.md.toc = toc


class C2CTocExtension(TocExtension):
    TreeProcessorClass = C2CTocTreeprocessor


def makeExtension(*args, **kwargs):  # noqa: N802
    return C2CTocExtension(*args, **kwargs)
