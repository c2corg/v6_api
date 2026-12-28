"""The parameters of the avalanche routes."""
# Read as strings and checked by the views: an invalid one is a 400 in the
# error envelope, where a type checked by FastAPI would answer its 422.

import re
from datetime import date

DATE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')

# the pattern of region_ids.PATTERN, for the OpenAPI document
REGION_ID_SCHEMA = {'pattern': r'^[A-Z]{2}(-[A-Z0-9]{1,6}){0,4}$'}

INVALID_DATE = 'invalid date (YYYY-MM-DD)'


def parse_day(value):
    """Return the date of a `YYYY-MM-DD`, None if it is none."""
    # this form only: fromisoformat takes 20261122 and 2026-W47 too
    if not DATE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None
