import logging
import re

from c2corg_api.markdown.wikilinks import WIKILINK_RE

log = logging.getLogger(__name__)

BBCODE_TAGS = [
    'b',
    'i',
    'u',
    's',
    'q',
    'c',
    'sup',
    'ind',
    'url',
    'email',
    'acr(onym)?',
    'colou?r',
    'picto',
    'p',
    'center',
    'right',
    'left',
    'justify',
    'abs(tract)?',
    'imp(ortant)?',
    'warn(ing)?',
    'col',
    'img',
    'quote',
]
BBCODE_REGEX = (
    [rf'\[{tag}\]' for tag in BBCODE_TAGS]
    + [rf'\[\/{tag}\]' for tag in BBCODE_TAGS]
    + [
        r'\[url([^\[\]]*?)\]',
        r'\[email([^\[\]]*?)\]',
        r'\[acr(onym)?([^\[\]]*?)\]',
        r'\[colou?r([^\[\]]*?)\]',
        r'\[picto([^\[\]]*?)\]',
        r'\[col([^\[\]]*?)\]',
        r'\[toc([^\[\]]*?)\]',
        r'\[img([^\[\]]*?)\]',
    ]
)
BBCODE_REGEX_ALL = re.compile('|'.join(BBCODE_REGEX))


def strip_bbcodes(s):
    """Remove all bbcodes from the given text."""
    if not s:
        return s
    else:
        return BBCODE_REGEX_ALL.sub(' ', s)


def get_title(title, title_prefix):
    return title_prefix + ' : ' + title if title_prefix else title


# the targets of the Markdown links and the bare URLs are not text to search
_MARKDOWN_LINK = re.compile(r'!?\[([^\]]*)\]\([^)]*\)')
_URL = re.compile(r'(?:https?://|www\.)\S+')
# [[routes/123/fr/slug|label]]: only the label is text
_WIKILINK = re.compile(WIKILINK_RE)


def to_plain_text(*texts):
    """Return the texts as one, without bbcodes, Markdown and wiki links and URLs."""
    plain = (strip_bbcodes(text) for text in texts if text)
    return ' '.join(
        _URL.sub(
            ' ', _MARKDOWN_LINK.sub(r'\1', _WIKILINK.sub(r'\g<label>', text))
        ).strip()
        for text in plain
    ).strip()
