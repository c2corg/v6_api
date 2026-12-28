from unittest import mock

from sqlalchemy import engine_from_config

import c2corg_api
from c2corg_api.tests import settings


def test_the_values_of_the_queries_stay_out_of_the_errors():
    with mock.patch.object(
        c2corg_api, 'engine_from_config', wraps=engine_from_config
    ) as create:
        c2corg_api.create_app(settings)
    assert create.call_args.kwargs['hide_parameters'] is True
