"""TEMPORARY: read the older outings of the partner sites (the backfill).

Delete with the other `backfill_*` files once the history is imported
(c2corg/v6_api#2763).

The harvest reads the latest reports of each site. A backfiller pages through
the older ones, a few pages at a time (`step`), from the newest down to a date
floor (`ctx.since`), and returns them as the adapter would: it reuses the
parsing of the adapter (its `_Run` and helpers), so a backfilled outing is the
row the harvest would have stored. The position of the walk is the cursor of
the result (`{'done': True, ...}` once the floor or the end of the site is
reached), stored by the job (`jobs/backfill_partner_outings.py`) and handed
back at the next step.

How each site lists its older reports (checked 2026-11-28):

- skitour.fr: the API takes a season (`a=2024`: Sept 2023 to Aug 2024) and up to
  1000 outings a page (`l`, `p`).
- gulliver.it: no list goes back; the page of a route lists all its reports,
  and the sitemaps list the routes (about 40 000).
- bivouak.net: `liste_des_sorties.php?id_sport=<bit>&start=<page>`, 30 cards a
  page, back to 2003.
- gipfelbuch.ch: the listing has a "more results" button: a POST of its form
  (`/conditions/list`, a token and the cookie of the listing page, an offset)
  answering the reports as JSON with the HTML template of a row; 130 000
  reports.
- skitourenportal.eu: `/<state>?page=N`, 16 reports a page, back to 2013.
- on-ice.it: the list of all the types stops after 10 pages, the list of one
  type (`onice_reports.php?type=1&u=0&start=N`, 60 rows) goes back to the start.

A cursor made by an older version of a backfiller is not migrated: reset the
source (`--reset`).
"""

import bisect
import datetime
import logging
import re
from collections import Counter
from typing import ClassVar, Protocol

from c2corg_api.partners import htmlparse, normalise
from c2corg_api.partners.adapter import ParseError, SourceDown, require_secrets
from c2corg_api.partners.model import FetchContext, FetchResult
from c2corg_api.partners.sources import (
    bivouak,
    gipfelbuch,
    gulliver,
    onice,
    skitour,
    skitourenportal,
)

log = logging.getLogger(__name__)


class Backfiller(Protocol):
    name: ClassVar[str]
    # the defaults of a step: pages of the listing, secondary requests
    # (detail pages, routes, summits) of new outings
    pages_per_run: ClassVar[int]
    details_per_run: ClassVar[int]

    def requests(self, pages: int, details: int) -> int:
        """Return the request budget of a step."""
        ...

    def step(self, ctx: FetchContext, pages: int, details: int) -> FetchResult: ...


def _done(cursor):
    return {**cursor, 'done': True}


def _floor_reached(kept, too_old):
    """Tell whether a page is past the floor: it had items, all too old."""
    return kept == 0 and too_old > 0


# -- skitour.fr --------------------------------------------------------------


def season_of(day):
    """Return the skitour season of a day: 2025 runs from 2024-09-01 to 2025-08-31."""
    return day.year + 1 if day.month >= 9 else day.year


class SkitourBackfill:
    """The seasons of the API, the newest first, 1000 outings a request.

    The API allows 1000 requests a day, shared with the harvest (about 100 a
    day): a season of a few thousand outings is a few requests.
    """

    name = 'skitour'
    PAGE_SIZE = 1000  # the most the API answers
    pages_per_run = 5
    details_per_run = 0

    def requests(self, pages, details):
        return pages + 1  # + a page of the topos

    def rewind(self, cursor, floor):
        """Return the cursor of a walk made with `floor`, now lowered.

        The seasons newer than the one of `floor` were read whole, and it too
        when `floor` is its first day: the walk goes on from the newest season
        it did not read whole, or from where it is when it has not got there.
        """
        season = season_of(floor)
        if floor == datetime.date(season - 1, 9, 1):
            season -= 1
        if cursor.get('season', 0) > season:
            return cursor
        return {'season': season, 'page': 1}

    def step(self, ctx, pages, details):
        adapter = skitour.SkitourAdapter()
        require_secrets(ctx, adapter.required_secrets)
        headers = {'cle': ctx.secrets['SKITOUR_API_KEY']}
        cursor = dict(ctx.cursor or {})
        season = cursor.get('season') or season_of(ctx.now.date())
        page = cursor.get('page') or 1
        result = FetchResult(outings=[], skipped=Counter())
        for _ in range(pages):
            if datetime.date(season, 8, 31) < ctx.since:
                break
            response = ctx.transport.get(
                skitour.API_URL,
                params={'c': 1, 'l': self.PAGE_SIZE, 'a': season, 'p': page},
                headers=headers,
            )
            items = adapter._items(response)
            for item in items:
                adapter._handle(item, ctx, result)
            if len(items) < self.PAGE_SIZE:
                season, page = season - 1, 1
            else:
                page += 1
        # the topos give the routes of the outings their facts: one more
        # request a step, read again by the harvest (it cycles through them)
        if adapter.CRAWL_TOPOS:
            adapter._crawl_topos(ctx, headers)
        result.cursor = {'season': season, 'page': page}
        if datetime.date(season, 8, 31) < ctx.since:
            result.cursor = _done(result.cursor)
        return result


# -- gulliver.it -------------------------------------------------------------

GULLIVER_SITEMAPS = f'{gulliver.SITE}/sitemap_index.xml'
# the cache key of the route slugs of the sitemaps
GULLIVER_ROUTE_LIST = 'sitemap:routes'
GULLIVER_MAX_FAILURES = 3  # failed requests in a row: is the site down?
_ROUTE_SITEMAP = re.compile(r'/route-sitemap\d*\.xml$')
_ROUTE_PAGE = re.compile(r'/itinerari/([^/]+)/$')


def _sitemap(ctx, url, tag):
    """Return the addresses of the `<tag>` entries of a sitemap."""
    response = ctx.transport.get(url)
    if response.status != 200:
        raise ParseError(f'{url}: HTTP {response.status}')
    entries = htmlparse.parse(response.text()).select(f'{tag} > loc')
    if not entries:
        raise ParseError(f'{url}: no entry')
    return [htmlparse.text_of(entry) for entry in entries]


def _route_slugs(ctx):
    """Return the slug of every route, sorted: read from the sitemaps, then cached.

    The sitemaps follow the last change of the routes: a route changed during
    the walk moves to the end and shifts the others, so a position in them is no
    cursor. The slugs do not move.
    """
    cached = ctx.lookups.get(GULLIVER_ROUTE_LIST)
    if cached is not None:
        return cached['slugs']
    slugs = set()
    for sitemap in _sitemap(ctx, GULLIVER_SITEMAPS, 'sitemap'):
        ours = sitemap.startswith(f'{gulliver.SITE}/')
        if ours and _ROUTE_SITEMAP.search(sitemap):
            for url in _sitemap(ctx, sitemap, 'url'):
                # the list of all routes ('/itinerari/') is in a sitemap too
                if match := _ROUTE_PAGE.search(url):
                    slugs.add(match[1])
    if not slugs:
        raise ParseError('no route in the sitemaps')
    found = sorted(slugs)
    ctx.lookups.put(GULLIVER_ROUTE_LIST, {'slugs': found})
    return found


class _GulliverRun(gulliver._Run):
    """The reports of a route page, as far as the floor, then each one alone.

    `budget` counts the requests of the step, route pages and reports alike:
    the more reports a route has to give, the fewer routes a step reads. A
    report already stored costs none.
    """

    def __init__(self, ctx, result, budget):
        super().__init__(ctx, result)
        # the floor is the floor: no look back before it
        self.floor = ctx.since
        self.budget = budget
        self.failures = 0

    def _get(self, url, unread, headers=None):
        """Return the response, None when the site fails for it.

        The walk goes past it: counted as `unread`, and as `lookup_failed` so
        that the step is `degraded`.
        """
        self.budget -= 1
        try:
            response = self.ctx.transport.get(url, headers=headers)
        except SourceDown:
            # one broken page must not stop the walk for ever
            self.failures += 1
            if self.failures >= GULLIVER_MAX_FAILURES:
                # the site down: the step is dropped, the cursor stays. Only
                # these addresses: the step ends here, past them
                self._probe()
                self.budget = 0
            log.warning('gulliver %s not read', url, exc_info=True)
            self.result.skipped[unread] += 1
            self.result.skipped['lookup_failed'] += 1
            return None
        self.failures = 0
        return response

    def _probe(self):
        """Ask for the latest reports: SourceDown when the site is down."""
        response = self.ctx.transport.get(
            gulliver.FRONT_PAGE_URL, params={'sorting': 'id'}
        )
        if response.status != 200:
            raise SourceDown(f'HTTP {response.status} from {gulliver.FRONT_PAGE_URL}')

    def route(self, url, below=None):
        """Read the reports of a route, those under the id `below` when given.

        Return `(True, None)` when the route is over, else `(False, below)`:
        the budget is spent, the reports under `below` (all if None) are left.
        """
        response = self._get(url, 'route_unread')
        if response is None:
            return True, None
        if response.status != 200:  # removed since the sitemaps were read
            self.result.skipped['route_gone'] += 1
            return True, None
        soup = htmlparse.parse(response.text())
        try:
            reports = gulliver.listed_reports(soup)
        except ValueError as e:
            self._item_error(url, e)
            return True, None
        route = gulliver.extract_route(soup)
        if route is None or not reports:
            self.result.skipped['route_without_reports'] += 1
            return True, None
        wanted = self._wanted(reports, below)
        if not wanted:
            return True, None
        route_id = wanted[0]['route_id']
        self.routes[route_id] = route
        stored = self.ctx.stored([r['id'] for r in wanted])
        kept = len(self.pending)
        finished = True
        for report in wanted:
            if report['id'] in stored:
                self.result.skipped['already_stored'] += 1
            elif self.budget <= 0:
                finished = False
                break
            else:
                self._read_alone(report)
            below = int(report['id'])
        if len(self.pending) > kept:
            self.ctx.lookups.put(f'route:{route_id}', route)
        return (True, None) if finished else (False, below)

    def _wanted(self, reports, below):
        """Return the reports to read, the highest id first (a stable order)."""
        mapped = normalise.map_activity('gulliver', reports[0]['code'])
        if mapped is None:  # the activity is the route's
            self.result.skipped[f'unmapped_activity:{reports[0]["code"]}'] += len(
                reports
            )
            return []
        wanted = []
        for report in reports:
            if below is not None and int(report['id']) >= below:
                continue
            if datetime.date.fromisoformat(report['date'][:10]) < self.floor:
                self.result.skipped['too_old'] += 1
                continue
            wanted.append(report)
        return sorted(wanted, key=lambda r: int(r['id']), reverse=True)

    def _read_alone(self, report):
        """Ask for a report alone, and keep it for its outing."""
        response = self._get(
            report['permalink'], 'report_unread', gulliver.FRAGMENT_HEADERS
        )
        if response is None:
            return
        if response.status != 200:  # removed since the route page was built
            self.result.skipped['report_lookup_empty'] += 1
            return
        try:
            report.update(gulliver.extract_fragment(response.text(), report['id']))
        except ValueError as e:
            self._item_error(report['id'], e)
            return
        self._report(report)


class GulliverBackfill:
    """The page of every route, by slug, and every report not stored yet.

    The cursor is the last route read to its end (`after`), and when a step
    stops in the middle of one, `route` and the lowest report id read (`below`).
    A page that fails is not asked again: the walk goes past it, the step is
    `degraded`.
    """

    name = 'gulliver'
    pages_per_run = 1
    details_per_run = 40  # requests for route pages and reports together

    def requests(self, pages, details):
        # the first step also reads the index and the sitemaps (41 today)
        return 60 + details

    def rewind(self, cursor, floor):
        """Return the cursor of a walk made with `floor`, now lowered: none.

        The routes passed dropped their older reports, and nothing says which
        had some: every route page is read again. The reports already stored
        are not asked again.
        """
        return {}

    def step(self, ctx, pages, details):
        cursor = ctx.cursor or {}
        after = cursor.get('after') or ''
        result = FetchResult(outings=[], skipped=Counter())
        # a route page and a report at least: a step always advances
        run = _GulliverRun(ctx, result, max(details, 2))
        slugs = _route_slugs(ctx)
        todo = slugs[bisect.bisect_right(slugs, after) :]
        over, unfinished = 0, {}
        for slug in todo:
            if run.budget <= 0:
                break
            below = cursor.get('below') if cursor.get('route') == slug else None
            finished, below = run.route(f'{gulliver.SITE}/itinerari/{slug}/', below)
            if not finished:
                if below is not None:
                    unfinished = {'route': slug, 'below': below}
                break
            after = slug
            over += 1
        run._build()
        result.cursor = {'after': after, 'left': len(todo) - over, **unfinished}
        if over == len(todo):
            result.cursor = _done(result.cursor)
        return result


# -- bivouak.net -------------------------------------------------------------

BIVOUAK_SPORTS = list(bivouak.SPORTS)  # the bits, in the order of the adapter
BIVOUAK_EMPTY = 'Aucune sortie'  # the text of a page past the end


class _BivouakRun(bivouak._Run):
    def __init__(self, ctx, result, details):
        super().__init__(ctx, result)
        self.max_detail_fetches = details

    def page(self, bit, start):
        """Return the drafts of a page of a list, and whether the list ends there."""
        response = self.ctx.transport.get(
            bivouak.LIST_URL, params={'id_sport': bit, 'start': start}
        )
        if response.status != 200:
            raise ParseError(f'liste_des_sorties {bit} {start}: HTTP {response.status}')
        soup = htmlparse.parse(response.text('utf-8'))
        cards = soup.select(bivouak.CARD)
        if not cards:
            if (
                soup.select_one('div.bk-lt') is None
                and BIVOUAK_EMPTY not in soup.get_text()
            ):
                raise ParseError(f'liste_des_sorties {bit} {start}: no list')
            return [], True
        too_old = self.result.skipped['too_old']
        drafts = []
        for card in cards:
            draft = self._card(card)
            if draft is not None:
                draft['bit'] = bit
                drafts.append(draft)
        return drafts, _floor_reached(
            len(drafts), self.result.skipped['too_old'] - too_old
        )


class BivouakBackfill:
    """The pages of the list of each sport, then the detail pages (10 s apart).

    `robots.txt` asks for 10 s between two requests: a step of 2 pages and 60
    detail pages takes 10 minutes. The topo of an outing (its route) is only on
    its detail page, and an outing over the cap is stored without it: the cap
    covers the 60 cards of 2 pages, so that none is left without its route.
    """

    name = 'bivouak'
    pages_per_run = 2
    details_per_run = 60

    def requests(self, pages, details):
        return pages + details

    def step(self, ctx, pages, details):
        cursor = dict(ctx.cursor or {})
        index = cursor.get('sport') or 0
        start = cursor.get('start') or 1
        result = FetchResult(outings=[], skipped=Counter())
        run = _BivouakRun(ctx, result, details)
        drafts = []
        for _ in range(pages):
            if index >= len(BIVOUAK_SPORTS):
                break
            page_drafts, end = run.page(BIVOUAK_SPORTS[index], start)
            drafts.extend(page_drafts)
            if end:
                index, start = index + 1, 1
            else:
                start += 1
        for draft in drafts:
            result.outings.append(run._locate(draft))
        result.cursor = {'sport': index, 'start': start}
        if index >= len(BIVOUAK_SPORTS):
            result.cursor = _done(result.cursor)
        return result


# -- gipfelbuch.ch -----------------------------------------------------------

GIPFELBUCH_LIST_URL = f'{gipfelbuch.SITE_URL}/conditions/list'
GIPFELBUCH_TOKEN = 'input#dvf_csrf_token'


def render_template(template, item):
    """Render a row of gipfelbuch as its script does (`dvf_template`).

    `{{#key}}...{{/key}}` is kept when the value is set, `{{key}}` replaced by
    the value. The site sends the values with `&` already escaped (`&amp;`),
    not the quotes: those are escaped here, so that a value never breaks an
    attribute.
    """
    out = template
    for key, value in item.items():
        if f'{{{{#{key}}}}}' in out:
            if value not in ('', 0, False):
                out = out.replace(f'{{{{#{key}}}}}', '').replace(f'{{{{/{key}}}}}', '')
            else:
                out = re.sub(
                    re.escape(f'{{{{#{key}}}}}') + '.*?' + re.escape(f'{{{{/{key}}}}}'),
                    '',
                    out,
                    flags=re.S,
                )
        text = '' if value is None else str(value)
        text = text.replace('"', '&quot;').replace('<', '&lt;').replace('>', '&gt;')
        out = out.replace(f'{{{{{key}}}}}', text)
    return out


class _GipfelbuchRun(gipfelbuch._Run):
    def __init__(self, ctx, result, details):
        super().__init__(ctx, result)
        self.max_detail_fetches = details


class GipfelbuchBackfill:
    """The "more results" of the listing (POST, JSON), then the summit pages.

    One GET of the listing for the form token and its cookie, then the POSTs
    of the form, `LIMIT` reports each from the offset of the cursor. Each
    report is rendered with the template of the answer and read by the
    adapter, as a row of the listing.
    """

    name = 'gipfelbuch'
    LIMIT = 66  # as the site asks
    pages_per_run = 10
    details_per_run = 15  # summits

    def requests(self, pages, details):
        return 1 + pages + details

    def step(self, ctx, pages, details):
        cursor = dict(ctx.cursor or {})
        offset = cursor.get('offset') or 0
        result = FetchResult(outings=[], skipped=Counter())
        run = _GipfelbuchRun(ctx, result, details)
        token = self._token(ctx)
        done = False
        for _ in range(pages):
            items, template = self._page(ctx, token, offset)
            if not items:
                done = True
                break
            kept, too_old = len(result.outings), result.skipped['too_old']
            for item in items:
                markup = render_template(template, item)
                article = htmlparse.parse(markup).select_one(gipfelbuch.ARTICLE)
                if article is None:
                    result.item_errors += 1
                    log.warning(
                        'gipfelbuch backfill: row %s unreadable', item.get('id')
                    )
                    continue
                run._article(article)
            offset += self.LIMIT
            if _floor_reached(
                len(result.outings) - kept, result.skipped['too_old'] - too_old
            ):
                done = True
                break
        result.cursor = {'offset': offset}
        if done:
            result.cursor = _done(result.cursor)
        return result

    @staticmethod
    def _token(ctx):
        response = ctx.transport.get(gipfelbuch.LIST_URL)
        if response.status != 200:
            raise ParseError(f'listing: HTTP {response.status}')
        field = htmlparse.parse(response.text('utf-8')).select_one(GIPFELBUCH_TOKEN)
        if field is None or not field.get('value'):
            raise ParseError('listing: no form token')
        return field['value']

    def _page(self, ctx, token, offset):
        """Return the reports from `offset` (`[]` past the end) and the template."""
        response = ctx.transport.post(
            GIPFELBUCH_LIST_URL,
            data={
                'dvf_csrf_token': token,
                'src_conditions': '',
                'src_conditions_region': '0',
                'src_conditions_type': '0',
                'filter_conditions_limit': str(self.LIMIT),
                'filter_conditions_offset': str(offset),
                'dvForm_subm': '1',
            },
            headers={'X-Requested-With': 'XMLHttpRequest'},
        )
        if response.status != 200:
            raise ParseError(f'conditions/list {offset}: HTTP {response.status}')
        try:
            data = response.json()
        except ValueError as e:
            raise ParseError(f'conditions/list {offset}: not JSON') from e
        if not isinstance(data, dict) or not isinstance(data.get('items'), list):
            raise ParseError(f'conditions/list {offset}: no items')
        # past the end: one item, a message ("Es wurden keine Einträge gefunden")
        items = [i for i in data['items'] if isinstance(i, dict) and 'id' in i]
        template = data.get('template')
        if items and not isinstance(template, str):
            raise ParseError(f'conditions/list {offset}: no template')
        return items, template


# -- skitourenportal.eu ------------------------------------------------------

SKITOURENPORTAL_STATES = list(skitourenportal.STATES)


class SkitourenportalBackfill:
    """The pages of each state, 16 reports a page, no other request."""

    name = 'skitourenportal'
    pages_per_run = 10
    details_per_run = 0

    def requests(self, pages, details):
        return pages

    def step(self, ctx, pages, details):
        adapter = skitourenportal.SkitourenportalAdapter()
        cursor = dict(ctx.cursor or {})
        index = cursor.get('state') or 0
        page = cursor.get('page') or 1
        result = FetchResult(outings=[], skipped=Counter())
        rows, markers = {}, {}
        for _ in range(pages):
            if index >= len(SKITOURENPORTAL_STATES):
                break
            kept, too_old = len(rows), result.skipped['too_old']
            _, has_next = adapter._page(
                ctx, result, rows, markers, SKITOURENPORTAL_STATES[index], page
            )
            if not has_next or _floor_reached(
                len(rows) - kept, result.skipped['too_old'] - too_old
            ):
                index, page = index + 1, 1
            else:
                page += 1
        for tour_id, row in rows.items():
            try:
                result.outings.append(
                    adapter._outing(row, markers.get(tour_id), result)
                )
            except ValueError as e:
                result.item_errors += 1
                log.warning('skitourenportal %s: %s', tour_id, e)
        result.cursor = {'state': index, 'page': page}
        if index >= len(SKITOURENPORTAL_STATES):
            result.cursor = _done(result.cursor)
        return result


# -- on-ice.it ---------------------------------------------------------------

ONICE_TYPES = list(onice.TYPES)


class _OniceRun(onice._Run):
    def __init__(self, ctx, result, details):
        super().__init__(ctx, result)
        self.max_detail_fetches = details

    def page(self, report_type, start):
        """Return the drafts of a page of the list of a type, and its rows."""
        response = self.ctx.transport.get(
            onice.LIST_URL, params={'type': report_type, 'u': 0, 'start': start}
        )
        if response.status != 200:
            raise ParseError(
                f'onice_reports {report_type} {start}: HTTP {response.status}'
            )
        soup = htmlparse.parse(onice.decode(response.body))
        columns = {
            onice._text(td).lower().rstrip('.'): i
            for i, td in enumerate(soup.select(onice.HEADER))
        }
        if not {'data', 'gita'} <= set(columns):
            raise ParseError(f'onice_reports {report_type} {start}: no list')
        rows = soup.select(onice.ROW)
        drafts = [d for d in (self._row(tr, columns) for tr in rows) if d is not None]
        return drafts, len(rows)


class OniceBackfill:
    """The list of each type, 60 rows a page, then the detail pages."""

    name = 'onice'
    pages_per_run = 5
    details_per_run = 15

    def requests(self, pages, details):
        return pages + details

    def step(self, ctx, pages, details):
        cursor = dict(ctx.cursor or {})
        index = cursor.get('type') or 0
        start = cursor.get('start') or 0
        result = FetchResult(outings=[], skipped=Counter())
        run = _OniceRun(ctx, result, details)
        drafts = []
        for _ in range(pages):
            if index >= len(ONICE_TYPES):
                break
            too_old = result.skipped['too_old']
            page_drafts, rows = run.page(ONICE_TYPES[index], start)
            drafts.extend(page_drafts)
            if rows < onice.PAGE_SIZE or _floor_reached(
                len(page_drafts), result.skipped['too_old'] - too_old
            ):
                index, start = index + 1, 0
            else:
                start += onice.PAGE_SIZE
        for draft in drafts:
            result.outings.append(run._outing(draft))
        result.cursor = {'type': index, 'start': start}
        if index >= len(ONICE_TYPES):
            result.cursor = _done(result.cursor)
        return result


BACKFILLERS: dict[str, type[Backfiller]] = {
    'skitour': SkitourBackfill,
    'gulliver': GulliverBackfill,
    'bivouak': BivouakBackfill,
    'gipfelbuch': GipfelbuchBackfill,
    'skitourenportal': SkitourenportalBackfill,
    'onice': OniceBackfill,
}
