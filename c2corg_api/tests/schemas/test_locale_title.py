"""The spaces around a locale title are removed."""

import pytest
from pydantic import ValidationError

from c2corg_api.schemas.document import LocaleSchema
from c2corg_api.schemas.image import ImageLocaleSchema
from c2corg_api.schemas.outing import OutingLocaleSchema


@pytest.mark.parametrize('schema', [LocaleSchema, OutingLocaleSchema])
def test_title_stripped(schema):
    locale = schema(lang='fr', title=' Mont Mirantin : face NE ')
    assert locale.title == 'Mont Mirantin : face NE'


def test_blank_title_missing():
    with pytest.raises(ValidationError) as error:
        LocaleSchema(lang='fr', title='   ')
    assert error.value.errors()[0]['type'] == 'missing'


def test_blank_image_title_default():
    # an image may have no title
    assert ImageLocaleSchema(lang='fr', title='  ').title == ''
