from datetime import date

from c2corg_api.itinevert.day_classes import (
    SATURDAY,
    SUNDAY,
    WEEKDAY,
    bank_holidays,
    day_class,
    department,
    easter,
    holiday_period,
    kind_of_day,
    timetable_change,
    timetable_year,
    zone,
)

GRENOBLE = '38185'
PARIS = '75056'
STRASBOURG = '67482'


def test_zone():
    assert department(GRENOBLE) == '38'
    assert zone(GRENOBLE) == 'A'
    assert zone(PARIS) == 'C'
    assert zone(STRASBOURG) == 'B'
    assert zone('2A004') == 'corsica'
    assert department('97411') == '974'
    assert zone('97411') is None
    assert zone(None) is None


def test_easter():
    assert easter(2026) == date(2026, 4, 5)
    assert easter(2027) == date(2027, 3, 28)


def test_bank_holidays():
    days = bank_holidays(2027)
    # Easter Monday, Ascension, Whit Monday
    assert {date(2027, 3, 29), date(2027, 5, 6), date(2027, 5, 17)} <= days
    assert date(2027, 3, 26) not in days
    # Good Friday in Alsace-Moselle
    assert date(2027, 3, 26) in bank_holidays(2027, alsace_moselle=True)


def test_kind_of_day():
    assert kind_of_day(date(2026, 12, 4)) == WEEKDAY
    assert kind_of_day(date(2026, 12, 5)) == SATURDAY
    assert kind_of_day(date(2026, 12, 6)) == SUNDAY
    # Christmas, a Friday
    assert kind_of_day(date(2026, 12, 25)) == SUNDAY
    assert kind_of_day(date(2026, 12, 26)) == SATURDAY
    assert kind_of_day(date(2026, 12, 26), STRASBOURG) == SUNDAY


def test_timetable_change():
    assert timetable_change(2026) == date(2026, 12, 13)
    assert timetable_change(2027) == date(2027, 12, 12)
    assert timetable_year(date(2026, 12, 12)) == 2026
    assert timetable_year(date(2026, 12, 13)) == 2027
    assert timetable_year(date(2027, 1, 9)) == 2027


def test_holiday_period():
    # the Christmas holidays of the zone A: from Saturday 19 to Sunday 3
    assert holiday_period(date(2026, 12, 18), 'A') is None
    assert holiday_period(date(2026, 12, 19), 'A') == (
        'christmas_holidays',
        date(2026, 12, 19),
    )
    assert holiday_period(date(2027, 1, 3), 'A') == (
        'christmas_holidays',
        date(2026, 12, 19),
    )
    assert holiday_period(date(2027, 1, 4), 'A') is None
    assert holiday_period(date(2027, 2, 6), 'C')[0] == 'winter_holidays'
    assert holiday_period(date(2027, 2, 6), 'A') is None
    assert holiday_period(date(2027, 2, 6), None) is None


def test_day_class_shared_by_the_saturdays_of_a_period():
    first = day_class(date(2027, 1, 9), GRENOBLE)
    assert first == day_class(date(2027, 1, 30), GRENOBLE)
    assert first.key == '2027:winter:saturday'
    # not the Sunday, not the holidays
    assert day_class(date(2027, 1, 10), GRENOBLE) != first
    assert day_class(date(2027, 2, 13), GRENOBLE).key == (
        '2027:winter_holidays-2027-02-13:saturday'
    )
    # the same Saturday out of holidays in Paris, during them in Grenoble
    assert day_class(date(2027, 2, 6), GRENOBLE).key == '2027:winter:saturday'
    assert day_class(date(2027, 2, 6), PARIS).key.startswith('2027:winter_holidays')


def test_day_class_cut_at_the_timetable_change():
    before = day_class(date(2026, 12, 5), GRENOBLE)
    after = day_class(date(2027, 1, 9), GRENOBLE)
    assert before.key == '2026:winter:saturday'
    assert before != after


def test_day_class_out_of_france():
    # no school holidays known: the seasons only
    assert day_class(date(2027, 2, 13), None).key == '2027:winter:saturday'
