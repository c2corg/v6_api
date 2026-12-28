"""The class of days of a date: the dates of a class share their timetables.

A class is a kind of day (weekday, Saturday, Sunday or bank holiday) in a
period: a school holiday period of the zone of the origin, or a season out of
the holidays. The classes are also cut at the yearly change of the timetables
(the second Sunday of December), so that a search computed before the change
is not used after it.

The school holidays are in school_holidays.json (see
scripts/itinevert/update_school_holidays.py).
"""

import json
import pathlib
from dataclasses import dataclass
from datetime import date, timedelta
from functools import cache

WEEKDAY = 'weekday'
SATURDAY = 'saturday'
SUNDAY = 'sunday'  # and bank holidays

SEASONS = {
    12: 'winter',
    1: 'winter',
    2: 'winter',
    3: 'spring',
    4: 'spring',
    5: 'spring',
    6: 'summer',
    7: 'summer',
    8: 'summer',
    9: 'autumn',
    10: 'autumn',
    11: 'autumn',
}

# the school holiday zone of each department (the academies of 2026)
_ZONE_DEPARTMENTS = {
    # Besançon, Bordeaux, Clermont-Ferrand, Dijon, Grenoble, Limoges, Lyon,
    # Poitiers
    'A': '25 39 70 90 24 33 40 47 64 03 15 43 63 21 58 71 89 07 26 38 73 74 '
    '19 23 87 01 42 69 16 17 79 86',
    # Aix-Marseille, Amiens, Lille, Nancy-Metz, Nantes, Nice, Normandie,
    # Orléans-Tours, Reims, Rennes, Strasbourg
    'B': '04 05 13 84 02 60 80 59 62 54 55 57 88 44 49 53 72 85 06 83 14 27 '
    '50 61 76 18 28 36 37 41 45 08 10 51 52 22 29 35 56 67 68',
    # Créteil, Montpellier, Paris, Toulouse, Versailles
    'C': '77 93 94 11 30 34 48 66 75 09 12 31 32 46 65 81 82 78 91 92 95',
    'corsica': '2A 2B',
}
ZONES = {
    department: zone
    for zone, departments in _ZONE_DEPARTMENTS.items()
    for department in departments.split()
}
# Alsace-Moselle has two more bank holidays
_ALSACE_MOSELLE = {'57', '67', '68'}


def department(insee: str | None) -> str | None:
    """Return the department of the INSEE code of a town."""
    if not insee or len(insee) != 5:
        return None
    return insee[:3] if insee.startswith('97') else insee[:2]


def zone(insee: str | None) -> str | None:
    """Return the school holiday zone of a town, None out of France."""
    return ZONES.get(department(insee))


def easter(year: int) -> date:
    """Return the Easter Sunday of a year (anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    return date(year, month, day + 1)


@cache
def bank_holidays(year: int, alsace_moselle: bool = False) -> frozenset[date]:
    sunday = easter(year)
    days = {
        date(year, 1, 1),
        sunday + timedelta(days=1),
        date(year, 5, 1),
        date(year, 5, 8),
        sunday + timedelta(days=39),
        sunday + timedelta(days=50),
        date(year, 7, 14),
        date(year, 8, 15),
        date(year, 11, 1),
        date(year, 11, 11),
        date(year, 12, 25),
    }
    if alsace_moselle:
        days |= {sunday - timedelta(days=2), date(year, 12, 26)}
    return frozenset(days)


def timetable_change(year: int) -> date:
    """Return the yearly change of the timetables: the 2nd Sunday of December."""
    first = date(year, 12, 1)
    return first + timedelta(days=(6 - first.weekday()) % 7 + 7)


def timetable_year(day: date) -> int:
    """Return the year of the timetables of a day.

    The timetables starting in December of a year are the ones of the next
    year.
    """
    return day.year + 1 if day >= timetable_change(day.year) else day.year


@cache
def _school_holidays() -> dict[str, list[tuple[str, date, date]]]:
    path = pathlib.Path(__file__).with_name('school_holidays.json')
    raw = json.loads(path.read_text(encoding='utf-8'))
    return {
        z: [
            (name, date.fromisoformat(s), date.fromisoformat(e))
            for name, s, e in periods
        ]
        for z, periods in raw.items()
    }


def holiday_period(day: date, holiday_zone: str | None):
    """Return the school holiday period of a day: (name, first day), or None."""
    for name, start, end in _school_holidays().get(holiday_zone, ()):
        if start <= day < end:
            return name, start
    return None


def kind_of_day(day: date, insee: str | None = None) -> str:
    alsace_moselle = department(insee) in _ALSACE_MOSELLE
    if day.weekday() == 6 or day in bank_holidays(day.year, alsace_moselle):
        return SUNDAY
    return SATURDAY if day.weekday() == 5 else WEEKDAY


@dataclass(frozen=True)
class DayClass:
    """The class of days of a date: its key names the cache of a search."""

    timetable_year: int
    period: str
    kind: str

    @property
    def key(self) -> str:
        return f'{self.timetable_year}:{self.period}:{self.kind}'


def day_class(day: date, insee: str | None = None) -> DayClass:
    """Return the class of days of a date, for an origin in the town `insee`.

    A holiday period is named by its first day: the same period of another
    year is another class. Out of the holidays, the season.
    """
    holidays = holiday_period(day, zone(insee))
    if holidays:
        period = f'{holidays[0]}-{holidays[1].isoformat()}'
    else:
        period = SEASONS[day.month]
    return DayClass(timetable_year(day), period, kind_of_day(day, insee))
