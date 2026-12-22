"""The status and restrictions of the FFVL sites, from its open data (#2806).

The FFVL publishes its sites (« Terrains de pratique de la FFVL », Licence
Ouverte 2.0) on data.gouv.fr, again every night: one JSON file of all its
sites, a few MB, whose address changes with each update (read from the
dataset first). A c2c take-off or landing is matched to a site by its `url`,
the page of the site on ffvl.fr (`.../sites_pratique/voir/1447`): no
matching by name or distance, a contributor links the two.

Only what changed is written, and only those waypoints get a new cache
version: about 120 changes in 7 weeks over the whole file (autumn 2026).
"""

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import requests
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from c2corg_api.harvest.harvester import Harvester, Payload, Stored
from c2corg_api.harvest.policy import Policy
from c2corg_api.models import DBSession
from c2corg_api.models.waypoint import Waypoint
from c2corg_api.models.waypoint_restriction import WaypointRestriction

log = logging.getLogger(__name__)

SOURCE = 'ffvl'
DATASET_URL = (
    'https://www.data.gouv.fr/api/1/datasets/'
    'terrains-de-pratique-de-la-ffvl-federation-francaise-de-vol-libre/'
)
FILE_TITLE = 'terrains.json'
USER_AGENT = 'camptocamp.org waypoint restrictions (+https://www.camptocamp.org)'
# a file of a few MB
TIMEOUT = (5, 60)

PARAGLIDING_TYPES = ('paragliding_takeoff', 'paragliding_landing')

# the file has about 2,600 sites: a much shorter one is broken, not the end of
# the sites (it would delete the restrictions of all the waypoints)
MIN_SITES = 1000

# the texts of the source kept, by column
TEXTS = {'restrictions': 'restrictions', 'warnings': 'warnings', 'alert': 'alert_msg'}

_PATH_ID = re.compile(r'(\d+)/?$')
# a text with neither letter nor digit ('.', '-'): none
_EMPTY = re.compile(r'^\W*$')


class FfvlRestrictionsHarvester(Harvester):
    """The FFVL sites file, once a day (one source)."""

    name = 'restrictions.ffvl'
    # republished every night; a status changes a few times a week in France
    policy = Policy(default_every=24 * 60)
    # the file is a few MB, the rows keep what matters
    keep_payloads_days = 0

    def sources(self):
        return ['terrains']

    def url(self, source):
        return DATASET_URL

    def fetch(self, source, state):
        dataset = _get(DATASET_URL).json()
        # the runner skips a file of the same content: no conditional GET (the
        # address of the file changes each night)
        payload = Payload.of(_get(file_url(dataset)))
        return LinkedPayload(
            payload.content,
            payload.content_type,
            payload.etag,
            payload.last_modified,
            links=current_links_sha256(),
        )

    def store(self, session, source, payload):
        if not payload.content:
            # an empty answer is a failed download, not a file without sites
            raise ValueError('FFVL sites: empty file')
        sites = parse(payload.content)
        return Stored(published=save(session, sites, datetime.now(UTC)))


@dataclass(frozen=True)
class LinkedPayload(Payload):
    """The FFVL file, and the waypoint links to the FFVL it is matched with.

    The runner stores a payload only when its sha256 changed: with the links in
    it, a url a contributor changed is matched again on the next run even when
    the file is the same (save still writes only the rows that changed).
    """

    links: bytes = b''

    @property
    def sha256(self):
        return hashlib.sha256(self.content + self.links).digest()


def _get(url):
    response = requests.get(url, headers={'User-Agent': USER_AGENT}, timeout=TIMEOUT)
    # an HTTP error is a failed fetch (recorded, retried), not an empty file
    response.raise_for_status()
    return response


def file_url(dataset):
    """Return the address of today's JSON file of the dataset."""
    for resource in dataset.get('resources') or []:
        if resource.get('title') == FILE_TITLE and resource.get('url'):
            return resource['url']
    raise ValueError(f'no {FILE_TITLE} in the FFVL dataset')


def suid_of(url):
    """Return the id of the FFVL site a URL is the page of, else None."""
    if not url:
        return None
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or '').lower()
    except ValueError:
        # a malformed url a contributor saved ('https://[ffvl.fr/...'): no
        # site, and the other waypoints are still matched
        return None
    if host != 'ffvl.fr' and not host.endswith('.ffvl.fr'):
        return None
    query = parse_qs(parts.query)
    for key in ('suid', 'id'):
        value = (query.get(key) or [''])[0]
        if value.isdigit():
            return value
    match = _PATH_ID.search(parts.path)
    return match.group(1) if match else None


def parse(content):
    """Return the restrictions of each site of the file, by its id (a string)."""
    try:
        data = json.loads(content)
    except json.JSONDecodeError as e:
        raise ValueError(f'FFVL sites: invalid JSON ({e})') from e
    if not isinstance(data, list):
        raise ValueError('FFVL sites: not a list of sites')
    sites = {}
    for site in data:
        if not isinstance(site, dict) or site.get('suid') is None:
            continue
        sites[str(site['suid'])] = {
            'status': _text(site.get('status')),
            **{column: _text(site.get(key)) for column, key in TEXTS.items()},
            'source_updated_at': _datetime(site.get('last_modification_datetime')),
        }
    # counted once read: entries without a suid or twice the same do not count
    if len(sites) < MIN_SITES:
        raise ValueError(f'FFVL sites: {len(sites)} sites, too few')
    return sites


def linked_waypoints(session):
    """Return the (id, url) of the take-offs and landings that may link the FFVL."""
    return session.execute(
        select(Waypoint.document_id, Waypoint.url)
        .where(
            Waypoint.waypoint_type.in_(PARAGLIDING_TYPES),
            Waypoint.redirects_to.is_(None),
            Waypoint.url.ilike('%ffvl.fr%'),
        )
        .order_by(Waypoint.document_id)
    ).all()


def links_sha256(session):
    """Return a digest of the waypoint links to the FFVL, to notice a change."""
    digest = hashlib.sha256()
    for waypoint_id, url in linked_waypoints(session):
        digest.update(f'{waypoint_id}\t{suid_of(url)}\n'.encode())
    return digest.digest()


def current_links_sha256():
    """Return links_sha256 read in a session of its own (fetch has none)."""
    with Session(DBSession.get_bind()) as session:
        return links_sha256(session)


def save(session, sites, now):
    """Write what changed for the waypoints linked to a site, return if any."""
    wanted = {}
    for waypoint_id, url in linked_waypoints(session):
        suid = suid_of(url)
        if suid in sites:
            wanted[waypoint_id] = {'source_ref': suid, **sites[suid]}

    rows = {
        row.waypoint_id: row
        for row in session.scalars(
            select(WaypointRestriction).where(WaypointRestriction.source == SOURCE)
        )
    }
    changed = []
    for waypoint_id, values in wanted.items():
        row = rows.get(waypoint_id)
        if row is None:
            row = WaypointRestriction(waypoint_id=waypoint_id, source=SOURCE)
            session.add(row)
        elif all(getattr(row, key) == value for key, value in values.items()):
            continue
        for key, value in values.items():
            setattr(row, key, value)
        row.fetched_at = now
        changed.append(waypoint_id)

    # a url changed or removed, a site gone from the file, a merged waypoint
    gone = sorted(set(rows) - set(wanted))
    if gone:
        session.execute(
            delete(WaypointRestriction).where(
                WaypointRestriction.source == SOURCE,
                WaypointRestriction.waypoint_id.in_(gone),
            )
        )
        changed += gone

    if changed:
        session.flush()
        # the waypoint pages, cached by version: their restrictions changed
        session.execute(
            text('SELECT guidebook.increment_cache_versions(:document_ids)'),
            {'document_ids': changed},
        )
    log.info(
        'FFVL restrictions: %d waypoints linked, %d changed', len(wanted), len(changed)
    )
    return bool(changed)


def _text(value):
    if value is None:
        return None
    value = str(value).strip()
    return None if _EMPTY.match(value) else value


def _datetime(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
