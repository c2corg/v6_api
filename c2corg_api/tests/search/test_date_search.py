"""The date filters of the outings, run by Elasticsearch.

`period` is a script (the year ignored), which only Elasticsearch runs: the
tests of `search_filters` only check the query built.
"""

from datetime import date

import pytest

from c2corg_api.models.outing import Outing, OutingLocale
from c2corg_api.tests.search import reset_search_index

OUTINGS = {
    # a leap year
    'jan_1st_2016': (date(2016, 1, 1), date(2016, 1, 1)),
    'feb_29th_2016': (date(2016, 2, 29), date(2016, 2, 29)),
    'mar_1st_2016': (date(2016, 3, 1), date(2016, 3, 1)),
    'jul_1st_2016': (date(2016, 7, 1), date(2016, 7, 1)),
    'dec_31st_2025': (date(2025, 12, 31), date(2025, 12, 31)),
    # over the new year
    'new_year_2026': (date(2025, 12, 30), date(2026, 1, 2)),
    'jan_15th_2026': (date(2026, 1, 15), date(2026, 1, 15)),
}


@pytest.fixture
def outings(session):
    documents = {
        title: Outing(
            activities=['skitouring'],
            date_start=start,
            date_end=end,
            locales=[OutingLocale(lang='en', title=title)],
        )
        for title, (start, end) in OUTINGS.items()
    }
    session.add_all(documents.values())
    session.flush()
    # a new index: the documents of the previous tests are rolled back in the
    # database but stay in the index
    reset_search_index(session)


def _titles(client, query):
    response = client.get(f'/outings?{query}&limit=100', status=200)
    return sorted(doc['locales'][0]['title'] for doc in response.json['documents'])


@pytest.mark.parametrize(
    ('query', 'expected'),
    [
        # a day: the outings of that day or going over it, whatever the year
        ('period=2026-01-01,2026-01-01', ['jan_1st_2016', 'new_year_2026']),
        ('period=2026-02-28,2026-02-28', ['feb_29th_2016']),
        ('period=2026-03-01,2026-03-01', ['mar_1st_2016']),
        # a range of days
        (
            'period=2020-06-01,2020-12-31',
            ['dec_31st_2025', 'jul_1st_2016', 'new_year_2026'],
        ),
        # over the new year
        (
            'period=2026-12-15,2027-01-20',
            ['dec_31st_2025', 'jan_15th_2026', 'jan_1st_2016', 'new_year_2026'],
        ),
        # from a day to the end of the year, from the start of the year to a day
        ('period=2016-01-01,', sorted(OUTINGS)),
        ('period=2026-12-31,', ['dec_31st_2025', 'new_year_2026']),
        ('period=,2026-01-15', ['jan_15th_2026', 'jan_1st_2016', 'new_year_2026']),
    ],
)
def test_period(client, outings, query, expected):
    assert _titles(client, query) == expected


@pytest.mark.parametrize(
    ('query', 'expected'),
    [
        # a lone date: that very day
        ('date=2026-01-01', ['new_year_2026']),
        ('date=2016-03-01,2016-07-01', ['jul_1st_2016', 'mar_1st_2016']),
        # from a date on, up to a date
        (
            'date=2025-12-31,',
            ['dec_31st_2025', 'jan_15th_2026', 'new_year_2026'],
        ),
        ('date=,2016-02-29', ['feb_29th_2016', 'jan_1st_2016']),
    ],
)
def test_date(client, outings, query, expected):
    assert _titles(client, query) == expected
