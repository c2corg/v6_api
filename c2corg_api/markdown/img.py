"""c2corg img extension for Python-Markdown.

Converts tags like
[img=<id>(<options>)(/)?](<caption>)?([/img])?
to advanced HTML img tags.
"""

import os
import re
from xml.etree import ElementTree  # nosec

from markdown.blockprocessors import BlockProcessor
from markdown.extensions import Extension

# \w\W pattern is a trick for capturing all, including new spaces
IMG_RE = r'(?:^|\n)\[img=(\d+)([a-z_ ]*)(/\]|\]([\w\W]*?)\[/img\])'

# loose pattern used to collect the ids of embedded images before parsing,
# it may match a bit more than IMG_RE (e.g. in code blocks)
IMG_ID_RE = re.compile(r'\[img=(\d+)')


def get_image_url(base_url, filename, size):
    """Return the media server URL of an image."""
    # built like the redirect of ImageProxyRest.get (views/image.py)
    if not size:
        return base_url + filename
    base, ext = os.path.splitext(filename)
    # the thumbnails of an SVG, and of a photo stored as AVIF by the image
    # service (c2corg/c2c_images#1264), are JPEG
    if ext in ('.svg', '.avif'):
        ext = '.jpg'
    return base_url + base + size + ext


class _ImageUrlResolver:
    """A `(document_id, size) -> url or None`, picklable (child processes)."""

    def __init__(self, base_url, filenames):
        """Keep the URL of the media server and the filenames of the images."""
        self.base_url = base_url
        # filenames maps image document ids (int) to filenames
        self.filenames = filenames

    def __call__(self, document_id, size):
        """Return the URL of an image, or None."""
        filename = self.filenames.get(int(document_id))
        if not filename:
            return None
        return get_image_url(self.base_url, filename, size)


class _ImageSizeResolver:
    """A `document_id -> (width, height) or None`, picklable."""

    def __init__(self, sizes):
        """Keep the sizes of the originals of the images."""
        # sizes maps image document ids (int) to the (width, height) of the
        # original image, either of them possibly None
        self.sizes = sizes

    def __call__(self, document_id):
        """Return the size of the original of an image, or None."""
        width, height = self.sizes.get(int(document_id), (None, None))
        if not width or not height:
            return None
        return width, height


def make_image_url_resolver(base_url, filenames):
    """Return a `(document_id, size) -> url or None` for `parse_code()`."""
    return _ImageUrlResolver(base_url, filenames)


def make_image_size_resolver(sizes):
    """Return a `document_id -> (width, height) or None` for `parse_code()`."""
    return _ImageSizeResolver(sizes)


class C2CImageExtension(Extension):
    def __init__(self, *args, **kwargs):
        """Take optional `*_secret_attribute` keyword arguments."""
        # names of the attributes holding the direct image URL, the size of
        # the original and the URL of the API proxy, renamed to c2c:url,
        # c2c:width, c2c:height and c2c:url-proxy after sanitizing (see
        # c2corg_api.markdown.parse_code)
        self._secret_attributes = {
            'url': kwargs.pop('url_secret_attribute', 'c2c:url'),
            'width': kwargs.pop('width_secret_attribute', 'c2c:width'),
            'height': kwargs.pop('height_secret_attribute', 'c2c:height'),
            'url-proxy': kwargs.pop('url_proxy_secret_attribute', 'c2c:url-proxy'),
        }
        super().__init__(*args, **kwargs)

    def extendMarkdown(self, md):  # noqa: N802
        self.md = md
        md.parser.blockprocessors.register(
            C2CImageBlock(md.parser, self.getConfigs(), self._secret_attributes),
            'c2c_imgblock',
            15,
        )


class C2CImageBlock(BlockProcessor):
    RE = re.compile(IMG_RE)

    def __init__(self, parser, config, secret_attributes):
        """Build the processor, see `C2CImageExtension.__init__`."""
        super().__init__(parser)
        self.config = config
        self._secret_attributes = secret_attributes

    def test(self, parent, block):
        return bool(self.RE.search(block))

    def run(self, parent, blocks):
        block = blocks.pop(0)
        m = self.RE.search(block)

        before = block[: m.start()]
        self.parser.parseBlocks(parent, [before])

        parent.append(self.build_element(m))

        after = block[m.end() :]
        self.parser.parseBlocks(parent, [after])

    def build_element(self, m):
        # group(1) is everything before the pattern
        # group(2) is the first group of the pattern
        img_id = m.group(1)
        options = m.group(2).split() if m.group(2) else []

        # the ids of the images shown, collected by get_embedded_image_ids()
        embedded_ids = getattr(self.parser.md, 'c2c_embedded_image_ids', None)
        if embedded_ids is not None:
            embedded_ids.append(int(img_id))
        caption = m.group(4).strip() if m.group(4) else ''

        position = 'inline'
        img_size = 'MI'
        for option in options:
            if option in ['left', 'right', 'center', 'inline']:
                position = option
            elif option == 'big':
                img_size = 'BI'
            elif option == 'small':
                img_size = 'SI'
            elif option == 'orig':
                img_size = ''

        img = ElementTree.Element('img')

        img_url = f'/images/proxy/{img_id}'

        if img_size:
            img_url += '?size=' + img_size

        img.set('alt', (caption or img_id).replace('\n', ' '))
        img.set(self._secret_attributes['url-proxy'], img_url)

        # direct URL to the media server, when the image is known. Clients
        # should prefer it to c2c:url-proxy, which costs one API request.
        resolve = getattr(self.parser.md, 'c2c_image_url_resolver', None)
        direct_url = resolve(img_id, img_size) if resolve else None
        if direct_url:
            img.set(self._secret_attributes['url'], direct_url)
        img.set('c2c:role', 'embedded-image')
        img.set('c2c:document-id', img_id)
        img.set('c2c:size', img_size)

        # the size of the original image, when known: the UI computes the
        # thumbnail's from it, and keeps its space while it loads
        resolve_size = getattr(self.parser.md, 'c2c_image_size_resolver', None)
        original_size = resolve_size(img_id) if resolve_size else None
        if original_size:
            img.set(self._secret_attributes['width'], str(original_size[0]))
            img.set(self._secret_attributes['height'], str(original_size[1]))

        fig = ElementTree.Element('figure')

        fig.append(img)
        fig.set('c2c:position', position)
        fig.set('c2c:role', 'embedded-figure')
        fig.set('c2c:size', img_size)

        if caption:
            img_caption = ElementTree.Element('figcaption')
            img_caption.text = caption
            fig.append(img_caption)

        return fig


def makeExtension(*args, **kwargs):  # noqa: N802
    return C2CImageExtension(*args, **kwargs)
