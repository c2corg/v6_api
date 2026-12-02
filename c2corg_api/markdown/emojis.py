"""Inspired from https://facelessuser.github.io/pymdown-extensions/extensions/emoji/."""

import copy
from xml.etree import ElementTree  # nosec

from markdown import Extension
from markdown.inlinepatterns import Pattern
from pymdownx import emoji1_db

from c2corg_api.markdown.emoji_databases import c2c_activities, c2c_waypoints

emoji1_db.SVG_CDN = 'https://cdn.jsdelivr.net/emojione/assets/svg/'

RE_EMOJI = r'(:[+\-\w]+:)'


class Emoji:
    def __init__(self, db_name, code, **kwargs):
        self.db_name = db_name
        self.code = code
        self.name = kwargs.pop('name')
        self.category = kwargs.pop('category')
        self.SVG_CDN = kwargs.pop('SVG_CDN')
        self.unicode = kwargs.pop('unicode', None)
        self.svg_name = kwargs.pop('svg_name', self.unicode)
        self.unicode_alt = kwargs.pop('unicode_alt', self.unicode)
        self.classes = kwargs.pop('classes', 'emoji')

        if not self.svg_name:
            raise ValueError('Please precise a SVG name')

    def get_alt(self, user_code):
        """Get alt form."""
        if self.unicode_alt is None:
            alt = user_code
        else:
            alt = ''.join([chr(int(c, 16)) for c in self.unicode_alt.split('-')])

        return alt

    def to_svg(self, user_code, attributes=None):
        """Return svg element."""
        # the names of the db and svg attributes (see C2CEmojiExtension)
        attributes = attributes or {}
        return ElementTree.Element(
            'img',
            {
                'c2c:role': 'emoji',
                attributes.get('db', 'c2c:emoji-db'): self.db_name,
                attributes.get('svg', 'c2c:svg-name'): self.svg_name,
                'alt': self.get_alt(user_code),
                'title': user_code,
            },
        )


class EmojiPattern(Pattern):
    def __init__(self, pattern, md, attributes=None):
        self.attributes = attributes

        self.emoji_index = {}

        self._append_to_index(emoji1_db)
        self._append_to_index(c2c_waypoints)
        self._append_to_index(c2c_activities)

        self.md = md
        Pattern.__init__(self, pattern)

    def _append_to_index(self, db):

        for code in db.emoji:
            kwargs = db.emoji[code]
            kwargs['SVG_CDN'] = kwargs.get('SVG_CDN', db.SVG_CDN)

            self.emoji_index[code] = Emoji(db_name=db.name, code=code, **kwargs)

        for code in db.aliases:
            self.emoji_index[code] = self.emoji_index[db.aliases[code]]

    def handleMatch(self, m):  # noqa: N802
        user_code = m.group(2)
        emoji = self.emoji_index.get(user_code, None)
        return emoji.to_svg(user_code, self.attributes) if emoji else user_code


class C2CEmojiExtension(Extension):
    def __init__(self, *args, **kwargs):
        """Take optional `*_secret_attribute` keyword arguments."""
        # names of the attributes holding the emoji database and SVG name,
        # renamed to c2c:emoji-db and c2c:svg-name after sanitizing (see
        # c2corg_api.markdown.parse_code)
        self._attributes = {
            'db': kwargs.pop('db_secret_attribute', 'c2c:emoji-db'),
            'svg': kwargs.pop('svg_secret_attribute', 'c2c:svg-name'),
        }
        super().__init__(*args, **kwargs)

    def extendMarkdown(self, md):  # noqa: N802

        # Add chars to the escape list. Don't just append as it modifies the
        # global list permanently. Make a copy and extend **that** copy so
        # that only this Markdown instance gets modified.
        escaped = copy.copy(md.ESCAPED_CHARS)
        for ec in [':']:
            if ec not in escaped:
                escaped.append(ec)
        md.ESCAPED_CHARS = escaped

        emj = EmojiPattern(RE_EMOJI, md, self._attributes)
        md.inlinePatterns.register(emj, 'c2c_emoji', 72)


def makeExtension(*args, **kwargs):  # noqa: N802
    return C2CEmojiExtension(*args, **kwargs)
