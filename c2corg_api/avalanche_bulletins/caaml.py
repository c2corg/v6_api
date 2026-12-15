"""The avalanche bulletins published as CAAML v6 by the EAWS services."""
# Their latest file, read as is (c2corg/v6_api#2683): no converter. The URLs,
# names and languages come from the EAWS metadata (eaws_metadata.py, a copy
# of eaws-regions' outline_properties, shipped by the pyavacore package). A
# file holds the bulletins of all the regions of its service (Euregio's, of
# the three regions of Euregio).

import json
from dataclasses import dataclass

import requests

from c2corg_api.avalanche_bulletins import eaws_metadata, region_registry, weather
from c2corg_api.avalanche_bulletins.cache import (
    TIMEOUT,
    USER_AGENT,
    UpstreamError,
    cached,
    main_date,
)


@dataclass(frozen=True)
class Service:
    url: str
    name: str
    website: str
    langs: tuple

    def url_for(self, region, lang):
        return self.url.format(region=region, lang=lang)

    def lang_for(self, lang):
        """Return the language to read: the one asked, else English."""
        if lang in self.langs:
            return lang
        return 'en' if 'en' in self.langs else self.langs[0]


# by EAWS region id (CH, AT-07...): derived from the EAWS metadata, native
# CAAML v6 services only (eaws_metadata.KIND_CAAML6)
SERVICES = {
    id_: Service(s.url, s.name, s.website, s.langs)
    for id_, s in eaws_metadata.native_services().items()
}


def service_of(region_id):
    """Return the id of the service of a region (CH-4231: CH), None if unknown."""
    service_id = region_registry.service_for_region(region_id)
    return service_id if service_id in SERVICES else None


def bulletins(service_id, lang):
    """Return the latest bulletins of a service, in a language it publishes."""
    service = SERVICES[service_id]
    lang = service.lang_for(lang)

    def fetch():
        response = request(service_id, lang)
        # no file out of season
        if response.status_code == 404:
            return []
        # as stored: without the weather of SLF (weather.extract)
        return [
            weather.extract(b)[0] for b in parse(response.content, service_id, lang)
        ]

    return cached(f'caaml:{service_id}:{lang}', fetch)


def request(service_id, lang, headers=None):
    """GET the latest file of a service: an answer 2xx, 304 or 404 (no file)."""
    url = SERVICES[service_id].url_for(service_id, lang)
    try:
        response = requests.get(
            url,
            headers={**(headers or {}), 'User-Agent': USER_AGENT},
            timeout=TIMEOUT,
        )
    except requests.exceptions.RequestException as e:
        raise UpstreamError(str(e)) from e
    if response.status_code not in (304, 404) and not response.ok:
        raise UpstreamError(f'{url} answered {response.status_code}')
    return response


def parse(content, service_id, lang):
    """Return the normalized bulletins of the latest file of a service."""
    service = SERVICES[service_id]
    url = service.url_for(service_id, lang)
    try:
        data = json.loads(content)
    except ValueError as e:
        raise UpstreamError(f'{url} is not JSON') from e
    found = _checked(data, url)
    try:
        return [_normalized(b, service) for b in found]
    except AttributeError as e:
        # a source or customData that is not an object
        raise UpstreamError(f'{url} is not CAAML v6: {e!r}') from e


def _checked(data, url):
    # the fields c2c relies on: a list of bulletins, their regions and validity
    try:
        found = data['bulletins']
        for b in found:
            if not all(isinstance(r['regionID'], str) for r in b['regions']):
                raise TypeError('a regionID is not a string')
            main_date(b['validTime'])
    except (KeyError, TypeError, ValueError) as e:
        raise UpstreamError(f'{url} is not CAAML v6: {e!r}') from e
    return found


def _normalized(bulletin, service):
    # the provider (for the attribution) and the day of the bulletin are not
    # always given
    bulletin.setdefault('source', {}).setdefault(
        'provider', {'name': service.name, 'website': service.website}
    )
    albina = bulletin.setdefault('customData', {}).setdefault('ALBINA', {})
    albina.setdefault('mainDate', main_date(bulletin['validTime']))
    return bulletin
