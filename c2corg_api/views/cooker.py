import logging
from typing import Any

from pydantic import ConfigDict, RootModel

from c2corg_api.views.markdown import (
    MAX_MARKDOWN_LENGTH,
    NOT_MARKDOWN_PROPERTY,
    cook,
    too_long_texts,
)
from c2corg_api.views.resource import write
from c2corg_api.web.responses.markdown import CookedMarkdowns

log = logging.getLogger(__name__)

# the documentation of the syntax (c2corg_api/markdown/README.md)
MARKDOWN_DOC = (
    'https://github.com/c2corg/v6_api/blob/master/c2corg_api/markdown/README.md'
)


def validate_markdowns(request, **kwargs):
    """Check that the body is a JSON object (of markdowns)."""
    # an invalid JSON body raises here: the catch-all error view answers it
    if not isinstance(request.json_body, dict):
        request.errors.add('body', '', 'Should be a JSON object')
        return
    for key in too_long_texts(request.json_body):
        request.errors.add('body', key, 'Too long')


class Markdowns(RootModel[dict[str, Any]]):
    """Texts in Markdown, to render as HTML."""

    # The body of POST /cooker (the description below replaces this
    # docstring): not an object, 422; validate_markdowns then checks that its
    # texts are not too long (400).

    model_config = ConfigDict(
        title='Markdowns',
        json_schema_extra={
            'description': 'Any keys, each with a text in Markdown, e.g. the '
            'fields of a locale (`description`, `summary`...). The answer has '
            'the same keys, each text rendered as HTML. The values of '
            + ', '.join(f'`{key}`' for key in sorted(NOT_MARKDOWN_PROPERTY))
            + ', and the empty values, are answered as they are. A text '
            f'longer than {MAX_MARKDOWN_LENGTH} characters is refused (400). '
            f'The syntax: [The Markdown of camptocamp.org]({MARKDOWN_DOC}).',
            'examples': [{'lang': 'en', 'description': '**bold**'}],
        },
    )


# A POST, though it changes nothing: the markdowns of a whole locale (tens of
# KB for a route description) do not fit in a URL. As a POST, it counts in
# the write quota of an authenticated user (security.rate_limiting): one per
# preview in the editor.
@write(validators=[validate_markdowns], json=False, body=Markdowns)
def cook_markdown(request):
    """Thi service is a stateless service that returns HTML values.

    * Input and output are dictionaries
    * keys are keep unmodified
    * values are parsed from markdown to HTML, only if key is not in
      c2corg_api.views.markdown.NOT_MARKDOWN_PROPERTY
    """
    return cook(request.json)


# its answer, for the OpenAPI document (web.responses)
cook_markdown.response_schema = CookedMarkdowns
