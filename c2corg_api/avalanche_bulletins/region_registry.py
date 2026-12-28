"""The regions of each service, explicitly (not by id prefix).

`eaws_regions/*.json` is a pinned, trimmed copy (id, end_date) of
eaws-regions' `public/micro-regions_properties/*.json` (commit 61e0004,
2026-12-14). Bump: fetch the tag/commit to use from
https://github.com/eaws-regions/eaws-regions, then for each
`micro-regions_properties/<id>_micro-regions.json` write
`c2corg_api/avalanche_bulletins/eaws_regions/<id>_micro-regions.json` keeping
only `id` and (when present) `end_date` (see docs/harvest.md). A hand-written
service (eaws_metadata.EXTRA_SERVICES) gives its own region ids directly,
EAWS or not.

The TOPR (`PL-12`) file includes the current split of its former single
region, from the live EAWS properties file.

A micro-region id does not always nest under the service of the same name:
`ES-CT-L-04` is ICGC's (`ES-CT`), not Lauegi's (`ES-CT-L`) -- see the
"ES-CT-L" of its id and `eaws_regions/ES-CT_micro-regions.json` where it is
actually listed. Hence an explicit registry, built from these files, rather
than `region_id.startswith(service_id)`.

A region a service's file does not list as a leaf, but that holds some of
its listed leaves (`CH-11` holds `CH-1112`, `CH-1113`), still belongs to it:
resolved as the ancestor of an explicit leaf, never by matching the id
against the (potentially wrong) service id itself, and only when no other
service holds leaves of it too (`AT`, `IT-32`: unknown, not one of them).
"""

import importlib.resources
import json
from functools import cache

from c2corg_api.avalanche_bulletins.eaws_metadata import EXTRA_SERVICES
from c2corg_api.avalanche_bulletins.region_ids import region_keys

_PACKAGE = 'c2corg_api.avalanche_bulletins.eaws_regions'


def regions_of(service_id, *, current=True):
    """Return the region ids of a service, current ones only by default."""
    regions = _by_service().get(service_id, {})
    return tuple(
        sorted(r for r, is_current in regions.items() if is_current or not current)
    )


def is_known(region_id):
    """Tell whether a region, retired or not, or one holding some, is listed."""
    return region_id in _all_keys()


def service_for_region(region_id):
    """Return the id of the service a region belongs to, None if unknown."""
    service_id = _by_region().get(region_id)
    return service_id if service_id is not None else _by_ancestor().get(region_id)


@cache
def _by_ancestor():
    # a region id not listed itself (CH-11), but the ancestor of ones that
    # are (CH-1112, CH-1113): resolved from the explicit leaves of its service
    # (region_keys: the same "holds" relationship bulletins are
    # filtered by), never from the service id alone (the bug ES-CT-L-04
    # showed). Only when one service holds it: AT, IT or IT-32 span several
    # services, none of which covers it whole. Computed once, so that a
    # region id from a request never grows a cache.
    holders = {}
    for service_id, regions in _by_service().items():
        for region_id in regions:
            for key in region_keys(region_id):
                holders.setdefault(key, set()).add(service_id)
    return {
        key: next(iter(services))
        for key, services in holders.items()
        if len(services) == 1
    }


@cache
def _all_keys():
    # every region listed and every region holding one (AT, which several
    # services share, too)
    return frozenset(
        key for region_id in _by_region() for key in region_keys(region_id)
    )


@cache
def _by_service():
    # {service_id: {region_id: is_current}}
    found = {}
    for path in importlib.resources.files(_PACKAGE).iterdir():
        if not path.name.endswith('_micro-regions.json'):
            continue
        service_id = path.name.removesuffix('_micro-regions.json')
        entries = json.loads(path.read_text())
        found[service_id] = {e['id']: 'end_date' not in e for e in entries}
    for id_, extra in EXTRA_SERVICES.items():
        found[id_] = {r: True for r in extra.get('regions', ())}
    return found


@cache
def _by_region():
    # a region id belongs to one service at most: the files (and
    # EXTRA_SERVICES) do not overlap
    return {
        region_id: service_id
        for service_id, regions in _by_service().items()
        for region_id in (service_id, *regions)
    }
