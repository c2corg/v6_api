"""The answer of the Markdown renderer (POST /cooker, views.cooker)."""

from typing import Any

from pydantic import ConfigDict, RootModel

from c2corg_api.views.markdown import NOT_MARKDOWN_PROPERTY


class CookedMarkdowns(RootModel[dict[str, Any]]):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The keys of the body, each text rendered as HTML (a string). '
                'The values of '
                + ', '.join(f'`{key}`' for key in sorted(NOT_MARKDOWN_PROPERTY))
                + ', and the empty values, are answered as they are.'
            ),
        }
    )
