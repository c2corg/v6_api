"""The bulletins of the services that publish no CAAML v6, read by pyAvaCore."""
# `eaws_metadata.KIND_PYAVACORE` services (c2corg/v6_api#2950). The request is
# ours (harvest framework: user agent, timeout, conditional headers, one
# source by URL), the parsing is a pyAvaCore processor's (`parse_json` and
# the like, which turn the format of the service into bulletins), and the
# bulletins are stored as the CAAML v6 of their JSON export, as those of
# caaml.py are.

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from avacore.avabulletins import Bulletins
from avacore.processor_NO import Processor as NorwayProcessor
from avacore.processor_NO import no_regions

from c2corg_api.avalanche_bulletins import caaml, eaws_metadata, store
from c2corg_api.avalanche_bulletins.cache import TIMEOUT, USER_AGENT, UpstreamError
from c2corg_api.avalanche_bulletins.harvesters import AVALANCHE_POLICY
from c2corg_api.harvest.harvester import Harvester, Payload, Stored

log = logging.getLogger(__name__)
OSLO = ZoneInfo('Europe/Oslo')


@dataclass(frozen=True)
class Feed:
    """One service read through pyAvaCore.

    `keys`: what a source is made of (a region id, for Norway: one request by
    region), `url`: the template of its URL (the `api` of the EAWS metadata,
    when not given), `parse`: (key, parsed JSON) -> pyAvaCore Bulletins.
    """

    id: str
    lang: str
    keys: tuple
    parse: Callable[[str, object], Bulletins]
    url: str = ''

    @property
    def service(self):
        return eaws_metadata.all_services()[self.id]

    def url_for(self, key):
        template = self.url or self.service.urls['api']
        # the micro-region of NVE is the last digits of its EAWS id
        return template.format(micro_region=key.removeprefix(f'{self.id}-'))


def _parse_norway(region_id, data):
    if not isinstance(data, list):
        raise ValueError('not a list of days')
    # pyAvaCore selects a single day and expects a following day's text as
    # the tendency, even when NVE only published one forecast.
    processor = NorwayProcessor()
    processor.fetch_time_dependant = False
    bulletins = Bulletins()
    for i, day in enumerate(data):
        if day.get('IsTendency'):
            continue
        next_text = data[i + 1].get('MainText') if i + 1 < len(data) else None
        for bulletin in processor.parse_json(region_id, [day, {'MainText': next_text}]):
            if not next_text:
                bulletin.tendency = []
            # The processor uses publication time alone as the ID and strips
            # fractional seconds (and any following offset). One publication
            # can forecast multiple dates.
            publication = datetime.fromisoformat(day['PublishTime'])
            if publication.tzinfo is None:
                publication = publication.replace(tzinfo=OSLO)
            bulletin.publicationTime = publication
            valid = bulletin.validTime
            valid.startTime = _oslo_time(valid.startTime)
            valid.endTime = _oslo_time(valid.endTime)
            bulletin.bulletinID = f'{region_id}_{valid.startTime.date()}'
            bulletins.append(bulletin)
    return bulletins


def _oslo_time(value):
    return (
        value.replace(tzinfo=OSLO) if value.tzinfo is None else value.astimezone(OSLO)
    )


FEEDS = {
    'NO': Feed(
        id='NO',
        lang='en',
        keys=tuple(no_regions),
        parse=_parse_norway,
    ),
}


def bulletins(feed, key, content):
    """Return the CAAML v6 bulletins of the answer of a service, normalized."""
    url = feed.url_for(key)
    try:
        data = json.loads(content)
    except ValueError as e:
        raise UpstreamError(f'{url} is not JSON') from e
    try:
        # no bulletin: no `bulletins` key in the export
        found = json.loads(feed.parse(key, data).to_json()).get('bulletins', [])
        return [caaml._normalized(b, feed.service) for b in found]
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as e:
        raise UpstreamError(f'{url} is not what pyAvaCore reads: {e!r}') from e


class PyAvaCoreHarvester(Harvester):
    """The services read through pyAvaCore (source: NO:NO-3011, service:key)."""

    name = 'avalanche.pyavacore'
    policy = AVALANCHE_POLICY
    # Spread the 24 requests to NVE over multiple scheduler ticks.
    requests_per_minute = 12

    def sources(self):
        return [f'{feed.id}:{key}' for feed in FEEDS.values() for key in feed.keys]

    def feed_of(self, source):
        service_id, _, key = source.partition(':')
        return FEEDS[service_id], key

    def url(self, source):
        feed, key = self.feed_of(source)
        return feed.url_for(key)

    def fetch(self, source, state):
        url = self.url(source)
        try:
            response = requests.get(
                url,
                headers={**state.conditional_headers(), 'User-Agent': USER_AGENT},
                timeout=TIMEOUT,
            )
        except requests.exceptions.RequestException as e:
            raise UpstreamError(str(e)) from e
        if response.status_code not in (304, 404) and not response.ok:
            raise UpstreamError(f'{url} answered {response.status_code}')
        return Payload.of(response)

    def store(self, session, source, payload):
        # no bulletin (404)
        if not payload.content:
            return Stored()
        feed, key = self.feed_of(source)
        found = bulletins(feed, key, payload.content)
        return Stored(
            store.save(session, feed.id, feed.lang, found, self.source_id(source))
        )
