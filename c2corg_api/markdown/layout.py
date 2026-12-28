"""The layout blocks of the texts: cards, columns, tabs and modules.

They let the members lay out a page of the wiki (a portal such as Itinévert)
without any change of code. Each marker is alone on its line:

    [cards]
    [Challenge Éco-mobilité](https://forum.camptocamp.org/t/372176) until June
    [[articles/121565|Our impact: hiking]]
    [/cards]

    [columns]
    A text
    [column]
    Another text
    [/columns]

    [tabs]
    [tab=Day outings]
    [module=outings count=3]
    [tab=Trips]
    [module=trips count=3]
    [/tabs]

are cooked as:

    <div c2c:role="cards"><p><a ...>...</a> until June<br />...</p></div>
    <div c2c:role="columns"><div c2c:role="column">...</div>...</div>
    <div c2c:role="tabs"><div c2c:role="tab" c2c:label="Day outings">
      <div c2c:role="module" c2c:module="outings" c2c:options="count=3"></div>
    </div>...</div>

The client shows each line of a [cards] block as a card (its first link, the
rest of the line as its description), in the order written, the columns side
by side and the tabs as tabs. A module is a part of the page that the client
computes (a search form, the latest outings...): the client of the page knows
its modules, the others show nothing. The blocks nest; a block without its
closing marker ends with the text.
"""

import re
from xml.etree import ElementTree  # nosec

from markdown.blockprocessors import BlockProcessor
from markdown.extensions import Extension

CARDS = 'cards'
COLUMNS = 'columns'
TABS = 'tabs'
CONTAINERS = (CARDS, COLUMNS, TABS)

# the most characters of the label of a tab
MAX_LABEL_LENGTH = 60

_NAME = r'[a-z][a-z0-9_-]{0,30}'
_OPEN_RE = re.compile(r'^ {0,3}\[(' + '|'.join(CONTAINERS) + r')\]\s*$')
_CLOSE_RE = re.compile(r'^ {0,3}\[/(' + '|'.join(CONTAINERS) + r')\]\s*$')
_COLUMN_RE = re.compile(r'^ {0,3}\[column\]\s*$')
_TAB_RE = re.compile(r'^ {0,3}\[tab=([^\]\n]{1,' + str(MAX_LABEL_LENGTH) + r'})\]\s*$')
_MODULE_RE = re.compile(
    r'^ {0,3}\[module=(' + _NAME + r')((?:[ \t]+' + _NAME + r'=[\w-]{1,60})*)\]\s*$'
)


def _text(lines):
    # no blank line around: it would end a paragraph with a line break
    return '\n'.join(lines).strip('\n')


def _is_start(line):
    return bool(_OPEN_RE.match(line) or _MODULE_RE.match(line))


class LayoutProcessor(BlockProcessor):
    """Cooks the layout blocks (see the module)."""

    def test(self, parent, block):
        return any(_is_start(line) for line in block.split('\n'))

    def run(self, parent, blocks):
        lines = blocks.pop(0).split('\n')
        start = next(i for i, line in enumerate(lines) if _is_start(line))
        if start:
            self.parser.parseBlocks(parent, ['\n'.join(lines[:start])])

        if match := _MODULE_RE.match(lines[start]):
            self._module(parent, match)
            rest = lines[start + 1 :]
            if rest:
                blocks.insert(0, '\n'.join(rest))
            return

        kind = _OPEN_RE.match(lines[start]).group(1)
        parts, rest = self._split(kind, lines[start + 1 :], blocks)

        if kind != CARDS:
            before = _text(parts[0][1])
            if kind == TABS:
                # a text before the first tab is shown before the tabs
                parts = parts[1:]
                if before.strip():
                    self.parser.parseChunk(parent, before)
            elif not before.strip() and len(parts) > 1:
                # [columns] followed by [column]
                parts = parts[1:]

        container = ElementTree.SubElement(parent, 'div')
        container.set('c2c:role', kind)
        if kind == CARDS:
            self.parser.parseChunk(container, _text(parts[0][1]))
        else:
            for label, part_lines in parts:
                part = ElementTree.SubElement(container, 'div')
                part.set('c2c:role', 'tab' if kind == TABS else 'column')
                if kind == TABS:
                    part.set('c2c:label', label.strip())
                self.parser.parseChunk(part, _text(part_lines))

        if rest:
            blocks[:0] = '\n'.join(rest).split('\n\n')

    def _module(self, parent, match):
        module = ElementTree.SubElement(parent, 'div')
        module.set('c2c:role', 'module')
        module.set('c2c:module', match.group(1))
        options = match.group(2).split()
        if options:
            module.set('c2c:options', ' '.join(options))

    def _split(self, kind, lines, blocks):
        """Return the parts of a block, [(label, lines)], and the lines after it.

        The parts are cut at the [column] or [tab=...] markers of this block, not
        at the ones of the blocks it holds. The block may span several blocks of
        the parser (blank lines): they are taken from `blocks` up to its closing
        marker only, so that a text of many blocks is read once.
        """
        parts = [(None, [])]
        opened = []
        i = -1
        while True:
            i += 1
            if i == len(lines):
                if not blocks:
                    return parts, []
                lines = ['', *blocks.pop(0).split('\n')]
                i = 0
            line = lines[i]
            if match := _OPEN_RE.match(line):
                opened.append(match.group(1))
            elif match := _CLOSE_RE.match(line):
                if not opened and match.group(1) == kind:
                    return parts, lines[i + 1 :]
                if opened and opened[-1] == match.group(1):
                    opened.pop()
            elif not opened and kind == COLUMNS and _COLUMN_RE.match(line):
                parts.append(('', []))
                continue
            elif not opened and kind == TABS and (match := _TAB_RE.match(line)):
                parts.append((match.group(1), []))
                continue
            parts[-1][1].append(line)


class C2CLayoutExtension(Extension):
    def extendMarkdown(self, md):  # noqa: N802
        # before the paragraphs, after the code blocks (a marker indented by 4
        # spaces is code)
        md.parser.blockprocessors.register(
            LayoutProcessor(md.parser), 'c2c_layout', 10.25
        )


def makeExtension(*args, **kwargs):  # noqa: N802
    return C2CLayoutExtension(*args, **kwargs)
