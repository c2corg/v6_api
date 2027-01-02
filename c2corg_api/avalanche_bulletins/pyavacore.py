"""The bulletins of the services that publish no CAAML v6, read by pyAvaCore."""
# `eaws_metadata.KIND_PYAVACORE` services (c2corg/v6_api#2950). The request is
# ours (harvest framework: user agent, timeout, conditional headers, one
# source by URL), the parsing is a pyAvaCore processor's (`parse_json` and
# the like, which turn the format of the service into bulletins), and the
# bulletins are stored as the CAAML v6 of their JSON export, as those of
# caaml.py are.

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from avacore import (
    processor_AD,
    processor_CZ,
    processor_ES_CT,
    processor_IS,
    processor_NO,
    processor_PL,
    processor_PL_12,
)
from avacore.avabulletin import Region
from avacore.avabulletins import Bulletins
from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring

from c2corg_api.avalanche_bulletins import (
    caaml,
    eaws_metadata,
    region_registry,
    store,
)
from c2corg_api.avalanche_bulletins.cache import (
    CET,
    TIMEOUT,
    USER_AGENT,
    UpstreamError,
)
from c2corg_api.avalanche_bulletins.harvesters import AVALANCHE_POLICY
from c2corg_api.harvest.harvester import Harvester, Payload, Stored

log = logging.getLogger(__name__)
OSLO = ZoneInfo('Europe/Oslo')
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
# elapsed time of a download: the timeouts only bound each read
MAX_DOWNLOAD_SECONDS = 30
MAX_TOPR_ARTICLE_BYTES = 128 * 1024


@dataclass(frozen=True)
class Feed:
    """One service read through pyAvaCore.

    `parse`: (key, content of the answer) -> pyAvaCore Bulletins (the key is
    the id of the service for a feed without keys). `keys`: one
    source, and one request, by key (a region id for Norway); none: a single
    source for the service. `url`: the template of the URL (`{date}`, today
    in CET; `{micro_region}`, the key without its service), by default the
    `api` of the EAWS metadata. `lang`: the language the bulletins are in.
    `coverage`: what it publishes, `bulletin`, or `rating` for the danger only.
    """

    id: str
    parse: Callable[[str, bytes], Bulletins]
    lang: str = 'en'
    keys: tuple = ()
    url: str = ''
    coverage: str = 'bulletin'

    @property
    def service(self):
        return eaws_metadata.all_services()[self.id]

    def sources(self):
        return [f'{self.id}:{key}' for key in self.keys] or [self.id]

    @property
    def url_template(self):
        return self.url or self.service.urls['api']

    def url_for(self, key):
        micro_region = (key or '').removeprefix(f'{self.id}-')
        return self.url_template.format(
            micro_region=micro_region, date=datetime.now(CET).date()
        )


def _json(processor):
    def parse(key, content):
        # `ValueError`: not JSON, not what the processor reads
        return processor.parse_json(key, json.loads(content))

    return parse


def _xml(processor):
    def parse(key, content):
        return processor.parse_xml(key, fromstring(content, forbid_dtd=True))

    return parse


def _topr(key, content):
    # Locate the expected article with literal searches before running the
    # processor's regexes, which assume TOPR's markup.
    start = content.find(b"<article class='topr-bulletin'")
    closing_tag = b'</article>'
    end = content.find(closing_tag, start) if start >= 0 else -1
    article_end = end + len(closing_tag)
    if end < 0 or article_end - start > MAX_TOPR_ARTICLE_BYTES:
        raise ValueError('missing or oversized TOPR bulletin article')
    bulletins = processor_PL_12.Processor().parse_html(
        key, content[start:article_end].decode('utf-8')
    )
    # TOPR issues one rating for both Tatra regions. Its processor tags the
    # now-retired PL-12 polygon; use the two current leaves instead.
    for bulletin in bulletins:
        bulletin.regions = [Region(id_) for id_ in region_registry.regions_of(key)]
    return bulletins


def _icgc(key, content):
    found = processor_ES_CT.Processor().parse_json(key, json.loads(content))
    for bulletin in found:
        # ICGC supplies an inclusive end *date*. Express it as the exclusive
        # midnight boundary so store.main_dates indexes every covered day.
        bulletin.validTime.endTime += timedelta(microseconds=1)
    return found


def _unrated(day):
    # A day NVE has not forecast yet is a placeholder: level 0, "No Rating",
    # published at 00:00 of that day, so newer than the forecast to come,
    # which it would hide (store). Level 0 is "not assessed", not "no snow".
    return str(day.get('DangerLevel')) == '0'


def _norway(region_id, content):
    data = json.loads(content)
    if not isinstance(data, list):
        raise ValueError('not a list of days')
    # pyAvaCore selects a single day and expects a following day's text as
    # the tendency, even when NVE only published one forecast.
    processor = processor_NO.Processor()
    processor.fetch_time_dependant = False
    bulletins = Bulletins()
    for i, day in enumerate(data):
        if day.get('IsTendency') or _unrated(day):
            continue
        following = data[i + 1] if i + 1 < len(data) else None
        next_text = None
        if following and not _unrated(following):
            next_text = following.get('MainText')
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


def _polish(key, content):
    processor = processor_PL.Processor()
    processor.lang = 'en'
    return processor.parse_json(key, json.loads(content))


FEEDS = {
    feed.id: feed
    for feed in (
        # one request by region
        Feed('NO', _norway, keys=tuple(processor_NO.no_regions)),
        Feed('IS', _xml(processor_IS.Processor())),
        Feed('CZ', _json(processor_CZ.Processor()), lang='cs'),
        Feed('PL', _polish),
        Feed('PL-12', _topr, lang='pl'),
        # the ratings only
        Feed('AD', _xml(processor_AD.Processor()), coverage='rating'),
        Feed('ES-CT', _icgc),
    )
}


def bulletins(feed, key, content):
    """Return the CAAML v6 bulletins of the answer of a service, normalized."""
    url = feed.url_for(key)
    try:
        # the region the processor is asked: the service itself, as in pyAvaCore
        parsed = feed.parse(key or feed.id, content)
        parsed.append_main_date()
        # no bulletin: no `bulletins` key in the export
        found = json.loads(parsed.to_json()).get('bulletins', [])
        found = _of_known_regions(feed, found)
        for b in found:
            if not b.get('dangerRatings') or any(
                not r.get('mainValue') for r in b['dangerRatings']
            ):
                raise ValueError('published bulletin has no usable danger rating')
            if feed.id == 'ES-CT':
                b['customData']['ALBINA']['mainDate'] = caaml.main_date(b['validTime'])
        return [caaml._normalized(b, feed.service) for b in found]
    except (
        KeyError,
        IndexError,
        TypeError,
        ValueError,
        AttributeError,
        ParseError,
        DefusedXmlException,
    ) as e:
        raise UpstreamError(f'{url} is not what pyAvaCore reads: {e!r}') from e


def _of_known_regions(feed, found):
    # the regions of the EAWS files only: a service may publish for more
    # (CZ-07 of Czechia), which no polygon draws
    known = set(region_registry.regions_of(feed.id))
    kept = []
    for bulletin in found:
        regions = [r for r in bulletin['regions'] if r['regionID'] in known]
        if len(regions) != len(bulletin['regions']):
            log.info('%s: regions not in the EAWS files left out', feed.id)
        if regions:
            kept.append({**bulletin, 'regions': regions})
    return kept


def _download(url, headers, opened, http):
    with http.get(
        url,
        headers={**headers, 'User-Agent': USER_AGENT},
        timeout=TIMEOUT,
        stream=True,
    ) as response:
        opened['response'] = response
        if opened.get('expired'):
            raise UpstreamError(f'{url} took too long to answer')
        if response.status_code in (304, 404):
            return Payload.of(response)
        if not response.ok:
            raise UpstreamError(f'{url} answered {response.status_code}')
        content = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            if len(content) + len(chunk) > MAX_RESPONSE_BYTES:
                raise UpstreamError(f'{url} answered with an oversized payload')
            content.extend(chunk)
        return Payload(
            bytes(content),
            response.headers.get('Content-Type'),
            response.headers.get('ETag'),
            response.headers.get('Last-Modified'),
        )


def download(url, headers, http=requests):
    """Return the Payload of a URL, downloaded in MAX_DOWNLOAD_SECONDS at most.

    `http`: a session of requests, to keep its connections between downloads.
    """
    # The deadline must hold while a read is pending (a server sending a
    # byte per timeout never trips `timeout`): download in a thread, and
    # close the response from here when time is up.
    outcome = {}
    opened = {}

    def run():
        try:
            outcome['payload'] = _download(url, headers, opened, http)
        except BaseException as e:
            outcome['error'] = e

    thread = threading.Thread(target=run, daemon=True, name='pyavacore')
    thread.start()
    thread.join(MAX_DOWNLOAD_SECONDS)
    if thread.is_alive():
        opened['expired'] = True
        response = opened.get('response')
        if response is not None:
            response.close()
        raise UpstreamError(f'{url} took too long to answer')
    if 'error' in outcome:
        e = outcome['error']
        if isinstance(e, requests.exceptions.RequestException):
            raise UpstreamError(str(e)) from e
        raise e
    return outcome['payload']


class PyAvaCoreHarvester(Harvester):
    """The services read through pyAvaCore (sources: `NO:NO-3011`, `IS`)."""

    name = 'avalanche.pyavacore'
    policy = AVALANCHE_POLICY
    # Spread the 24 requests to NVE over multiple scheduler ticks.
    requests_per_minute = 12

    def sources(self):
        return [source for feed in FEEDS.values() for source in feed.sources()]

    def feed_of(self, source):
        service_id, _, key = source.partition(':')
        return FEEDS[service_id], key or None

    def url(self, source):
        feed, key = self.feed_of(source)
        return feed.url_for(key)

    def fetch(self, source, state):
        feed, key = self.feed_of(source)
        url = feed.url_for(key)
        # A validator for yesterday's ICGC URL cannot validate today's.
        headers = {} if '{date}' in feed.url_template else state.conditional_headers()
        return download(url, headers)

    def store(self, session, source, payload):
        # no bulletin (404)
        if not payload.content:
            return Stored()
        feed, key = self.feed_of(source)
        found = bulletins(feed, key, payload.content)
        return Stored(
            store.save(session, feed.id, feed.lang, found, self.source_id(source))
        )
