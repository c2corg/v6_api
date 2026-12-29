"""Keeps the useful links of the lines, from the `website` of OpenStreetMap.

- `website`: the page of the line itself, where its operator publishes the
  timetable. The operators rebuild their sites, and OpenStreetMap follows late:
  each page is asked for, and left out when it is gone.
- `network_website`: the site of the network, when most of the links of its
  lines lead to the same one. Another page than the one of the line counts too.

    links.py lines.geojsonl
"""

import http.client
import os
import re
import sys
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urlsplit

from reconcile import read, write

KEYS = ('ref', 'network', 'website')
TIMEOUT = 10
# sites that are not the one of a network
SHARED_HOSTS = {'transitapp.com', 'storage.googleapis.com', 'www.facebook.com'}
GONE = (404, 410)


def site_of(url):
    """Return the site of a http(s) address, else None."""
    try:
        parts = urlsplit(url or '')
    except ValueError:
        return None
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        return None
    return f'{parts.scheme}://{parts.netloc}/'


def is_line_page(url, ref):
    """Tell whether an address has the number of the line: lignes/bus-44."""
    if not ref or not site_of(url):
        return False
    parts = urlsplit(url)
    path = unquote(f'{parts.path}?{parts.query}').lower()
    # "S 31C" may be written s31c or s-31c
    number = '[^a-z0-9]?'.join(re.findall(r'[a-z]+|[0-9]+', ref.lower()))
    return bool(number and re.search(rf'(?<![a-z0-9]){number}(?![a-z0-9])', path))


def final_url(url):
    """Return where an address leads, None when the page is gone.

    A site that is slow, down, or that refuses robots, proves nothing.
    """
    # http(s) only: see site_of
    request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # nosec B310
            return response.geturl()
    except urllib.error.HTTPError as error:
        return None if error.code in GONE else url
    except OSError, ValueError, http.client.HTTPException:
        return url


def check(urls, fetch=final_url):
    """Ask for the pages: the sites side by side, one page at a time of each."""
    by_site = defaultdict(list)
    for url in sorted(set(urls)):
        by_site[site_of(url)].append(url)
    with ThreadPoolExecutor(16) as pool:
        checked = pool.map(lambda site: [(u, fetch(u)) for u in site], by_site.values())
        return {url: final for site in checked for url, final in site}


def network_sites(lines):
    """Return the site of each network: the one of most of its links, two at least."""
    sites = defaultdict(Counter)
    for line in lines:
        site = site_of(line.get('website'))
        if line.get('network') and site and urlsplit(site).netloc not in SHARED_HOSTS:
            # the same site, with www. or not
            sites[line['network']][site.replace('://www.', '://')] += 1
    names = {}
    for line in lines:
        site = site_of(line.get('website'))
        if site:
            names.setdefault(site.replace('://www.', '://'), site)
    result = {}
    for network, counts in sites.items():
        site, count = counts.most_common(1)[0]
        if count >= 2 and count * 2 > counts.total():
            result[network] = names[site]
    return result


def add_links(lines, fetch=final_url):
    """Set the links of the lines (their properties), in place."""
    sites = network_sites(lines)
    pages = check(
        [
            line['website']
            for line in lines
            if is_line_page(line.get('website'), line.get('ref'))
        ],
        fetch,
    )
    for line in lines:
        website = line.pop('website', None)
        # gone, or sent to another page than the one of the line
        if website in pages and is_line_page(pages[website], line.get('ref')):
            line['website'] = website
        site = sites.get(line.get('network'))
        if site:
            line['network_website'] = site


def main(path):
    # one line at a time: the drawings of all of them do not fit in memory
    lines = []
    for feature in read(path):
        properties = feature['properties']
        lines.append({k: properties[k] for k in KEYS if properties.get(k)})
    before = sum('website' in line for line in lines)
    add_links(lines)

    def features():
        for feature, line in zip(read(path), lines, strict=True):
            feature['properties'].pop('website', None)
            feature['properties'].update(line)
            yield feature

    write(path + '.links', features())
    os.replace(path + '.links', path)
    pages = sum('website' in line for line in lines)
    sites = sum('network_website' in line for line in lines)
    print(
        f'links: {pages} pages of lines kept out of {before}, '
        f'{sites} lines with the site of their network'
    )


if __name__ == '__main__':
    main(sys.argv[1])
