"""The answers of the user routes."""

import datetime
from typing import Any

from pydantic import ConfigDict, Field, RootModel

from c2corg_api.web.responses import Inline


class UiPreference(Inline):
    v: Any = Field(description='The value, any JSON but null.')
    t: datetime.datetime


class UiPreferences(RootModel[dict[str, UiPreference]]):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The UI preferences of the user, by key: the value and when the '
                'server stored it.'
            ),
        }
    )
