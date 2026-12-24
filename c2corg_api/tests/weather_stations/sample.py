"""The sample file of Météo-France: rows cut from the files of 06 and 73.

data/H_sample.csv, as published (2026-12-24):

- 06004002 ANTIBES-GAROUPE (75 m): below the mountain stations;
- 06073005 ISOLA 2000: 18 to 19 December, the snow from 23 to 54 cm;
- 06120401 AURON -S-: a row with a doubtful wind direction (QDD 2);
- 06153400 MILLEFONTS-NIVOSE: automatic, wind and snow, 18 December;
- 73040400 Bessans: read by an observer, 06:00 and 12:00, with new snow.
"""

import csv
import gzip
import io
import os

PATH = os.path.join(os.path.dirname(__file__), 'data', 'H_sample.csv')

ISOLA = 'meteofrance:06073005'
AURON = 'meteofrance:06120401'
MILLEFONTS = 'meteofrance:06153400'
BESSANS = 'meteofrance:73040400'


def rows():
    """Return the rows of the sample, as dicts of their non-empty fields."""
    with open(PATH, newline='') as f:
        return [
            {name: value for name, value in row.items() if value}
            for row in csv.DictReader(f, delimiter=';')
        ]


def header():
    with open(PATH, newline='') as f:
        return f.readline().strip().split(';')


def row(code, when, **values):
    """Return a row of the sample, some fields changed."""
    found = next(
        r for r in rows() if r['NUM_POSTE'] == code and r['AAAAMMJJHH'] == when
    )
    return {**found, **values}


def file(items=None):
    """Return a file of these rows (default: the sample), gzipped as published."""
    text = io.StringIO()
    writer = csv.DictWriter(
        text, header(), delimiter=';', restval='', lineterminator='\n'
    )
    writer.writeheader()
    writer.writerows(rows() if items is None else items)
    return gzip.compress(text.getvalue().encode())
