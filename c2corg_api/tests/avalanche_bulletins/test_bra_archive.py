"""The archive of the bulletins of Météo-France (avalanche_bulletins.bra_archive)."""

from datetime import date, datetime

import pytest

from c2corg_api.avalanche_bulletins import bra_archive, snow, store
from c2corg_api.avalanche_bulletins.bra import InvalidBulletin
from c2corg_api.tests.avalanche_bulletins.test_store import content

FILE = bra_archive.File('BELLEDONNE', datetime(2021, 2, 10, 14, 28), 'X.xml', 'X.pdf')


def bulletin(name):
    [found] = bra_archive.bulletins(content(name), FILE)
    return found


def page(*names, kind='xml'):
    """The page of a directory, as files.data.gouv.fr answers it."""
    return '<a href="../">..</a>' + ''.join(
        f'<a href="/data/BULLETIN/BRA/2021/12/29/{kind}/{n}.{kind}">{n}.{kind}</a>'
        for n in names
    )


def test_files():
    day = date(2021, 12, 29)
    names = ('Aspe%20Ossau_20211229153643', 'ARAVIS_20211229151152')
    aravis, aspe = bra_archive.files(day, page(*names), page(*names, kind='pdf'))
    assert aravis.massif == 'ARAVIS'
    assert aravis.published == datetime(2021, 12, 29, 15, 11, 52)
    # the address as the page gives it
    assert aspe.xml == (
        'https://files.data.gouv.fr/meteofrance/data/BULLETIN/BRA/2021/12/29/xml/'
        'Aspe%20Ossau_20211229153643.xml'
    )
    assert aspe.pdf == aspe.xml.replace('/xml/', '/pdf/').replace('.xml', '.pdf')
    assert bra_archive.files(day, '') == []


def test_pdf_of_another_name():
    # since autumn 2023: spelled otherwise, in UTC (an hour less, two in summer)
    for day, xml, pdf in (
        (date(2024, 1, 15), 'Aspe%20Ossau_20240115153643', 'ASPE-OSSAU_20240115143927'),
        (
            date(2026, 5, 30),
            'Embrunnais%20Parpaillon_20260530160400',
            'EMBRUNAIS-PARPAILLON_20260530140622',
        ),
    ):
        # not the ones of another massif, nor of another time
        others = (f'ARAVIS{pdf[-15:]}', f'{pdf[:-6]}090000')
        pdfs = page(pdf, *others, kind='pdf')
        [file] = bra_archive.files(day, page(xml), pdfs)
        assert file.pdf.endswith(f'/pdf/{pdf}.pdf')
        # none rather than a wrong one
        far = (f'{pdf[:-6]}080000', *others)
        [file] = bra_archive.files(day, page(xml), page(*far, kind='pdf'))
        assert file.pdf is None
        # the only one of the massif that day, whatever its time
        [file] = bra_archive.files(day, page(xml), page(*others, kind='pdf'))
        assert file.pdf.endswith(f'/pdf/{others[1]}.pdf')


def test_candidates_of_a_day():
    eve = bra_archive.files(
        date(2021, 12, 28),
        page(
            # the amendment of the morning is for its own day
            'COUSERANS_20211228074350',
            'COUSERANS_20211228150000',
            # corrected an hour later
            'COUSERANS_20211228160000',
            'ARAVIS_20211228150000',
            # none in the afternoon
            'VERCORS_20211228111615',
        ),
    )
    same_day = bra_archive.files(
        date(2021, 12, 29),
        page('COUSERANS_20211229074350', 'COUSERANS_20211229150000'),
    )
    # two days before: only for the massif without publication since
    older = bra_archive.files(
        date(2021, 12, 27),
        page('ARAVIS_20211227150000', 'THABOR_20211227140000', 'THABOR_20211227150000'),
    )
    found = bra_archive.candidates([eve, older], same_day)
    assert [(f.massif, f.published.day, f.published.hour) for f in found] == [
        ('THABOR', 27, 15),
        ('VERCORS', 28, 11),
        ('ARAVIS', 28, 15),
        ('COUSERANS', 28, 16),
        ('COUSERANS', 29, 7),
    ]


@pytest.mark.parametrize(
    ('year', 'day', 'published', 'danger', 'trend'),
    [
        # no DATEVALIDITE, a publication in UTC with seven decimals
        (2016, '2016-03-26', '14:38:52+00:00', (2, 2, 2, None), 'increasing'),
        (2018, '2018-01-11', '14:37:08+01:00', (3, 2, 3, '2000'), 'decreasing'),
        # in an envelope, which reads as no bulletin without this module
        (2021, '2021-02-11', '14:30:03+01:00', (3, 2, 3, '2200'), 'increasing'),
    ],
)
def test_former_formats(year, day, published, danger, trend):
    b = bulletin(f'BRA_8_{year}.xml')
    assert b['regions'] == [{'regionID': 'FR-08', 'name': 'BELLEDONNE'}]
    assert b['customData']['ALBINA'] == {'mainDate': day}
    time = datetime.fromisoformat(b['publicationTime'])
    assert time.replace(microsecond=0).isoformat().endswith(published)
    found = store.summary(b)
    names = ('max_rating', 'rating_low', 'rating_high', 'elevation_bound')
    assert tuple(found[n] for n in names) == danger
    assert [t['tendencyType'] for t in b['tendency']] == [trend]
    assert b['avalancheActivity']['comment']
    assert b['customData']['MeteoFrance']['archive'] == {'xml': 'X.xml', 'pdf': 'X.pdf'}


def test_snow_and_wind():
    # as drawn in its PDF
    b = bulletin('BRA_8_2021.xml')
    meteofrance = b['customData']['MeteoFrance']
    wind = meteofrance['weather']['forecasts'][0]['wind']
    assert wind[1] == {'direction': 'NW', 'speed': 30}
    published = datetime.fromisoformat(b['publicationTime'])
    new, cover = snow.from_meteofrance(meteofrance, published)
    assert new[date(2021, 2, 9)] == {
        'new_snow': [{'elevation': 1800, 'min': 10, 'max': 10}],
        'new_snow_forecast': False,
    }
    # the snow of the evening and the night to come
    assert new[date(2021, 2, 10)]['new_snow_forecast'] is True
    assert cover[date(2021, 2, 10)]['depth'][1] == {
        'elevation': 2000,
        'north': 210,
        'south': 180,
    }


def test_new_snow_of_two_sectors():
    xml = content('BRA_8_2021.xml').replace(
        b'DATE="2021-02-09T00:00:00" SS241="10" SS242="-1"',
        b'DATE="2021-02-09T00:00:00" SS241="10" SS242="5"',
    )
    [b] = bra_archive.bulletins(xml, FILE)
    days = b['customData']['MeteoFrance']['newSnow']['days']
    day = next(d for d in days if d['date'] == '2021-02-09')
    assert (day['min'], day['max']) == (5, 10)


def test_format_of_today():
    b = bulletin('BRA_3.xml')
    assert b['regions'][0]['regionID'] == 'FR-03'
    assert b['tendency'][0]['tendencyType'] == 'steady'


def test_without_danger():
    # the first and last bulletins of a season: information, no danger
    xml = content('BRA_8_2018.xml').replace(b'RISQUE1="2"', b'RISQUE1="-1"', 1)
    xml = xml.replace(b'RISQUE2="3"', b'RISQUE2=""', 1)
    [b] = bra_archive.bulletins(xml, FILE)
    assert store.summary(b)['max_rating'] is None


def test_published_empty():
    xml = (
        b'<?xml version="1.0" encoding="utf-8"?>\n<Bulletins nombre="0">\n</Bulletins>'
    )
    assert bra_archive.bulletins(xml, FILE) == []


def test_andorra_left_out():
    xml = content('BRA_8_2021.xml').replace(b'ID="8"', b'ID="71"')
    assert bra_archive.bulletins(xml, FILE) == []


@pytest.mark.parametrize('xml', [b'', b'<html/>', b'not xml'])
def test_not_a_bulletin(xml):
    # an error, never an empty answer: the file is listed
    with pytest.raises(InvalidBulletin):
        bra_archive.bulletins(xml, FILE)
