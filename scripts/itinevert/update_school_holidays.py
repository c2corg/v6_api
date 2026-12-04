"""Update the school holidays of c2corg_api/itinevert/school_holidays.json.

The French school holidays per zone, from the open data of the ministry of
education (data.education.gouv.fr, dataset fr-en-calendrier-scolaire, Licence
Ouverte). To run when a new school year is published (about a year ahead):

    python scripts/itinevert/update_school_holidays.py

The days of holidays of a period are [start, end): the end is the first day of
school again. The one-day bridges (Ascension) are left out.
"""

import json
import pathlib
import urllib.parse
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

URL = (
    'https://data.education.gouv.fr/api/explore/v2.1/catalog/datasets/'
    'fr-en-calendrier-scolaire/records'
)
TARGET = (
    pathlib.Path(__file__).resolve().parents[2]
    / 'c2corg_api'
    / 'itinevert'
    / 'school_holidays.json'
)
PARIS = ZoneInfo('Europe/Paris')
ZONES = {'Zone A': 'A', 'Zone B': 'B', 'Zone C': 'C', 'Corse': 'corsica'}
PERIODS = {
    'Vacances de la Toussaint': 'autumn_holidays',
    'Vacances de Noël': 'christmas_holidays',
    "Vacances d'Hiver": 'winter_holidays',
    'Vacances de Printemps': 'spring_holidays',
    "Vacances d'Été": 'summer_holidays',
}


def _day(value):
    return datetime.fromisoformat(value).astimezone(PARIS).date().isoformat()


def fetch(year):
    where = f'annee_scolaire="{year}" and population in ("-", "Élèves")'
    query = urllib.parse.urlencode(
        {
            'select': 'description,start_date,end_date,zones',
            'where': where,
            'group_by': 'description,start_date,end_date,zones',
            'limit': 100,
        }
    )
    request = urllib.request.Request(
        f'{URL}?{query}', headers={'User-Agent': 'c2corg-api'}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)['results']


def main():
    first = datetime.now(PARIS).year - 1
    holidays = {zone: [] for zone in ZONES.values()}
    for year in range(first, first + 3):
        for row in fetch(f'{year}-{year + 1}'):
            zone = ZONES.get(row['zones'])
            period = PERIODS.get(row['description'].strip())
            if zone and period:
                holidays[zone].append(
                    [period, _day(row['start_date']), _day(row['end_date'])]
                )
    for periods in holidays.values():
        periods.sort(key=lambda p: p[1])
    # a period per line
    zones = ',\n'.join(
        f' "{zone}": [\n'
        + ',\n'.join(f'  {json.dumps(period)}' for period in periods)
        + '\n ]'
        for zone, periods in holidays.items()
    )
    TARGET.write_text('{\n' + zones + '\n}\n', encoding='utf-8')
    print(TARGET, {zone: len(periods) for zone, periods in holidays.items()})


if __name__ == '__main__':
    main()
