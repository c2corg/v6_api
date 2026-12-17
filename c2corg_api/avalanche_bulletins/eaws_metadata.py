"""The EAWS avalanche warning services.

From pyAvaCore's metadata (a copy of eaws-regions'
`outline_properties/index.json`, shipped as its package data,
`avacore/pyAvaCore.py.json`) and a few hand-written ones (`EXTRA_SERVICES`,
for services outside the EAWS metadata, e.g. a future avalanche.ca, a
NZ or JP one).

One entry (`Service`) by EAWS region (CH, AT-07...) or hand-written id, each
a `kind`:
- `caaml6`: a native CAAML v6 file, read by c2corg_api.avalanche_bulletins.caaml;
- `pyavacore`: read through a pyAvaCore processor (c2corg/v6_api#2950, by
  c2corg_api.avalanche_bulletins.pyavacore: the services of its `FEEDS`);
- `custom`: an own mapper and harvester, as c2corg_api.avalanche_bulletins.
  meteofrance for FR (Météo-France is in the EAWS metadata too, but c2c
  reads it its own way, not through pyAvaCore).

`regions_of`/`service_for_region` (region_registry.py) answer which regions
a service covers, EAWS ones (eaws_regions/*.json) or the ones `EXTRA_SERVICES`
gives directly: never assume an `EXTRA_SERVICES` region id looks like an
EAWS one (no `XX-` pattern, no EAWS tile).
"""

import json
import pkgutil
from dataclasses import dataclass, field

KIND_CAAML6 = 'caaml6'
KIND_PYAVACORE = 'pyavacore'
KIND_CUSTOM = 'custom'

# SLF's API does not spell "CAAMLv6" in its URL though its format is one
# (https://aws.slf.ch/api/bulletin/caaml/{lang}/json): confirmed by
# pyAvaCore's own dispatch (avacore.processors.new_processor, CH ->
# processor_caamlv6.Processor) and the bulletins c2c already reads from it
_NATIVE_CAAML_OVERRIDE = {'CH'}

# FR (Météo-France) is in the EAWS metadata (pyAvaCore has a processor for
# it), but c2c reads it its own way (c2corg_api.avalanche_bulletins.
# meteofrance: a different API, a different region id scheme, FR-03)
_CUSTOM_KIND = {'FR': KIND_CUSTOM}

# dead metadata: every language 404s (verified live, 2026-12-14) and
# pyAvaCore itself never selects it (BulletinProvider.get() special-cases
# IT-25-SO-LI to its ALPSOLUT entry, never to this one)
_DEAD_AWS = {('IT-25-SO-LI', 'AINEVA')}

# Upstream metadata mistakes, verified live (GET, 2026-12-14): a language of
# `api:lang` that answers 404 while the others of the same service answer
# 200 must be dropped (see docs/harvest.md for the probe table).
LANG_OVERRIDES = {
    'ES-AR': ('en', 'es', 'fr'),  # de, it, ca, oc 404 on the real service
}

# Hand-written services outside the EAWS/pyAvaCore metadata: merged after
# the derived ones, overriding the same id. Empty for now; the shape a new
# one takes (not a real service, for illustration only):
EXTRA_SERVICES = {
    # 'CA-BC': {
    #     'name': 'Avalanche Canada',
    #     'kind': KIND_CAAML6,
    #     'urls': {
    #         'en': 'https://www.avalanche.ca',
    #         'fr': 'https://www.avalanche.ca/fr',
    #         'api': 'https://api.avalanche.ca/forecasts/{lang}/{region}.json',
    #         'api:lang': ['en', 'fr'],
    #     },
    #     # not EAWS ids: never assume a `XX-` pattern or an EAWS tile
    #     'regions': ('CA-BC-01', 'CA-BC-02'),
    # },
}


@dataclass(frozen=True)
class Service:
    """One avalanche warning service, EAWS-derived or hand-written."""

    id: str
    name: str
    website: str
    kind: str
    urls: dict = field(default_factory=dict)
    # kind == caaml6 only: the `api` URL template and the languages it serves
    url: str = ''
    langs: tuple = ()


def all_services():
    """Return every service, by id (EAWS-derived, then EXTRA_SERVICES)."""
    found = {}
    for region in _load():
        aws_list = [
            aws for aws in region['aws'] if (region['id'], aws['name']) not in _DEAD_AWS
        ]
        if aws_list:
            found[region['id']] = _service(region['id'], _pick_aws(aws_list))
    for id_, extra in EXTRA_SERVICES.items():
        found[id_] = Service(
            id=id_,
            name=extra['name'],
            website=_website(extra['urls']),
            kind=extra['kind'],
            urls=extra['urls'],
            url=extra['urls'].get('api', ''),
            langs=tuple(extra['urls'].get('api:lang', ())),
        )
    return found


def native_services():
    """Return the CAAML v6 services (read by caaml.py), by id."""
    return {id_: s for id_, s in all_services().items() if s.kind == KIND_CAAML6}


def _pick_aws(aws_list):
    # the service representative of the region: the CAAML v6 one if there
    # is one (c2corg_api.avalanche_bulletins.caaml fetches it), else one
    # with a usable api (a pyAvaCore processor, PR 2), else the first (a
    # website only, no feed)
    for aws in aws_list:
        if 'CAAMLv6' in aws['url'].get('api', ''):
            return aws
    for aws in aws_list:
        if aws['url'].get('api'):
            return aws
    return aws_list[0]


def _service(region_id, aws):
    urls = aws['url']
    api = urls.get('api', '')
    kind = _kind(region_id, api)
    langs = _langs(region_id, urls) if kind == KIND_CAAML6 else None
    if kind == KIND_CAAML6 and langs is None:
        kind, langs = KIND_PYAVACORE, ()  # no api:lang, no override: not sane
    return Service(
        id=region_id,
        name=aws['name'],
        website=_website(urls),
        kind=kind,
        urls=urls,
        url=api if kind == KIND_CAAML6 else '',
        langs=langs or (),
    )


def _kind(region_id, api):
    if 'CAAMLv6' in api or region_id in _NATIVE_CAAML_OVERRIDE:
        return KIND_CAAML6
    return _CUSTOM_KIND.get(region_id, KIND_PYAVACORE)


def _langs(region_id, urls):
    if region_id in LANG_OVERRIDES:
        return LANG_OVERRIDES[region_id]
    declared = urls.get('api:lang')
    return tuple(declared) if declared else None


def _website(urls):
    # the English page, else the first two-letter (language) key: as
    # pyAvaCore's own BulletinProvider.get() picks one absent the lang asked
    return urls.get('en') or next((u for k, u in urls.items() if len(k) == 2), '')


def _load():
    raw = pkgutil.get_data('avacore', 'pyAvaCore.py.json')
    return json.loads(raw)
