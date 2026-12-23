"""The answers of the avalanche bulletins (web.avalanche_bulletins)."""
# The bulletins are CAAML v6, as their services publish them: only what our
# code reads or adds is described, the rest is left open.

from pydantic import ConfigDict, Field

from c2corg_api.web.responses import Inline, JsonObject, RawAnswer, ResponseModel


class CaamlRegion(Inline):
    model_config = ConfigDict(extra='allow')

    regionID: str = Field(description='An EAWS region id.')  # noqa: N815


class CaamlValidTime(Inline):
    model_config = ConfigDict(extra='allow')

    startTime: str = Field(  # noqa: N815
        description='ISO 8601, in CET when without offset.'
    )
    endTime: str = Field(  # noqa: N815
        description='ISO 8601, in CET when without offset.'
    )


class CaamlBulletin(ResponseModel):
    model_config = ConfigDict(
        extra='allow',
        json_schema_extra={
            'description': (
                'A bulletin in CAAML v6 (JSON), as its service publishes it: see '
                '[CAAML](https://www.caaml.org/). For the bulletins of '
                'Météo-France, converted from their BRA; for those of the SLF, '
                'without their weather (`customData.CH.weather`).'
            ),
        },
    )

    regions: list[CaamlRegion]
    validTime: CaamlValidTime  # noqa: N815
    source: JsonObject = Field(
        None,
        description='Its `provider` (`name`, `website`), for the attribution: '
        'set by c2c when the service does not give it.',
    )
    customData: JsonObject = Field(  # noqa: N815
        None,
        description='`ALBINA.mainDate`: the day the bulletin is valid for '
        '(YYYY-MM-DD), set by c2c when the service does not give it.',
    )


class AvalancheBulletins(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The bulletins covering the region (or one of its '
                'sub-regions), in the language asked when its service publishes '
                'it, else English. For `latest`, those still valid: none out of '
                'season.'
            ),
        }
    )

    bulletins: list[CaamlBulletin]


BULLETIN_PDF = RawAnswer(
    description='The PDF of the last bulletin of Météo-France for the massif.',
    media_type='application/pdf',
    schema={'type': 'string', 'format': 'binary'},
    headers={
        'Content-Disposition': {
            'description': 'Shown in the browser, as `BRA-<region_id>.pdf`.',
            'schema': {'type': 'string'},
        },
    },
)
