"""Fetch a page of another site for the link checker, safely.

The URLs are written by users: the server must not be made to request its
own network (the database, redis, cloud metadata...). Every request, and
every redirection, goes to a public address only: the host is resolved, all
its addresses must be public, and the connection is made to that address
(not resolved again, which could give another one). Only http and https on
their usual ports.
"""

import html
import ipaddress
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit, urlunsplit

import certifi
import urllib3
import urllib3.connection
from urllib3.exceptions import (
    ConnectTimeoutError,
    NewConnectionError,
    ProtocolError,
    ReadTimeoutError,
    SSLError,
)

USER_AGENT = (
    'camptocamp-linkcheck/1.0 (+https://forum.camptocamp.org/c/'
    'site-et-association/site-c2c-suggestions-bugs-et-problemes/136)'
)

PORTS = {'http': 80, 'https': 443}
MAX_REDIRECTS = 5
MAX_BYTES = 256 * 1024
CONNECT_TIMEOUT = 10
# for the whole answer, redirections included
TOTAL_TIMEOUT = 20

# kinds of errors (LinkCheck.error)
DNS = 'dns'  # no such domain
DNS_TEMPORARY = 'dns_temporary'
PRIVATE = 'private'  # resolves to an address of a private network
PORT = 'port'  # not the usual port of http(s)
SCHEME = 'scheme'  # a redirection to another scheme than http(s)
REFUSED = 'refused'
TLS = 'tls'  # expired, self-signed, for another name...
# a certificate whose chain is incomplete: browsers complete it, not us
TLS_CHAIN = 'tls_chain'
TIMEOUT = 'timeout'
CONNECTION = 'connection'
TOO_MANY_REDIRECTS = 'too_many_redirects'
# an address the caller does not allow (a thumbnail redirected off the image
# servers of the video sites, web.videos): never stored
NOT_ALLOWED = 'not_allowed'

_TITLE_RE = re.compile(rb'<title[^>]*>(.*?)</title\s*>', re.IGNORECASE | re.DOTALL)
_META_CHARSET_RE = re.compile(rb'<meta[^>]+charset=["\']?([\w-]+)', re.IGNORECASE)
_CONTENT_CHARSET_RE = re.compile(r'charset=["\']?([\w-]+)', re.IGNORECASE)


@dataclass
class Answer:
    """What a URL gave: the last answer after the redirections, or an error."""

    url: str
    # the URLs requested, the first one included
    urls: list = field(default_factory=list)
    # the HTTP status of each answer received (redirections included)
    statuses: list = field(default_factory=list)
    http_status: int | None = None
    error: str | None = None
    content_type: str = ''
    # the start of the body, decoded (pages only)
    text: str = ''
    # the body of an image, when asked (fetch(..., image=True)): None when
    # larger than MAX_BYTES
    body: bytes | None = None
    title: str | None = None
    # the https address of the last page (http), answering as it: the address
    # to write in its place (see checker.https_upgrade)
    upgraded: str | None = None

    @property
    def final_url(self):
        if self.upgraded:
            return self.upgraded
        if not self.urls:
            return self.url
        return _without_consent_marker(self.urls[-1], self.urls[:-1])

    @property
    def permanently_moved(self):
        """Whether it was redirected, by permanent redirections only (301, 308)."""
        # the same page over https (upgraded): as permanent as its redirections
        redirections = self.statuses[:-1]
        if not redirections:
            return bool(self.upgraded)
        return all(s in (301, 308) for s in redirections)


# the cookie consent page of Google (EU), on the way to a page of Google or
# YouTube: it sends a client without cookies back with ?ucbcb=1 added, a
# marker of no use to a visitor (not an address to write in a text)
_CONSENT_HOST_RE = re.compile(r'^consent\.(?:google|youtube)\.[a-z.]+$')
_CONSENT_MARKER = 'ucbcb=1'


def _without_consent_marker(url, before):
    """Drop the marker the consent page added (before: the urls before it)."""
    if not any(_CONSENT_HOST_RE.match(urlsplit(u).hostname or '') for u in before):
        return url
    parts = urlsplit(url)
    params = parts.query.split('&')
    if _CONSENT_MARKER not in params:
        return url
    query = '&'.join(p for p in params if p != _CONSENT_MARKER)
    return urlunsplit(parts._replace(query=query))


class FetchError(Exception):
    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


def resolve_public(host, port):
    """Return a public address of a host, or raise FetchError."""
    # all its addresses must be public: a name that also resolves to a
    # private address is refused (the connection could go there)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        if e.errno in (socket.EAI_NONAME, getattr(socket, 'EAI_NODATA', -5)):
            raise FetchError(DNS) from e
        raise FetchError(DNS_TEMPORARY) from e
    except UnicodeError as e:
        raise FetchError(DNS) from e
    addresses = []
    for family, _, _, _, sockaddr in infos:
        address = ipaddress.ip_address(sockaddr[0])
        if not address.is_global or address.is_multicast:
            raise FetchError(PRIVATE)
        addresses.append((family != socket.AF_INET, str(address)))
    if not addresses:
        raise FetchError(DNS)
    # IPv4 first
    return sorted(addresses)[0][1]


def _redirected(url, location):
    """Return the address a redirection leads to, with the #fragment kept."""
    # a Location without a fragment keeps the one of the address redirected
    # (RFC 9110, 10.2.2), as browsers do: #page=187 of a PDF moved to https;
    # an empty one (/b#) too is a fragment of the Location: no #page=187 kept
    new = urljoin(url, location)
    fragment = urlsplit(url).fragment
    if not fragment or '#' in location:
        return new
    return urlunsplit(urlsplit(new)._replace(fragment=fragment))


def _target(url):
    """Return (scheme, host, port, path) of an http(s) URL, or raise FetchError."""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in PORTS:
        raise FetchError(SCHEME)
    try:
        port = parts.port or PORTS[scheme]
    except ValueError as e:
        raise FetchError(PORT) from e
    if port != PORTS[scheme]:
        raise FetchError(PORT)
    host = (parts.hostname or '').rstrip('.')
    if not host:
        raise FetchError(DNS)
    path = urlunsplit(('', '', parts.path or '/', parts.query, ''))
    return scheme, host, port, path


class _Watchdog:
    """Shut the connections of a fetch down at its deadline."""

    # the read timeout of a socket applies to each read: a server sending a
    # byte now and then never reaches it, and would keep the link checker
    # waiting; shutting the socket down stops any read in progress (headers,
    # body)

    def __init__(self, deadline):
        self.fired = False
        self._sockets = []
        self._lock = threading.Lock()
        self._timer = threading.Timer(max(0.0, deadline - time.monotonic()), self._fire)
        self._timer.daemon = True
        self._timer.start()

    def watch(self, sock):
        # a copy: TLS takes the socket over, the copy still reaches the
        # connection
        copy = sock.dup()
        with self._lock:
            self._sockets.append(copy)
            fired = self.fired
        if fired:
            _shutdown(copy)

    def _fire(self):
        with self._lock:
            self.fired = True
            sockets = list(self._sockets)
        for sock in sockets:
            _shutdown(sock)

    def stop(self):
        self._timer.cancel()
        # a shutdown in progress ends before its sockets are closed
        self._timer.join()
        for sock in self._sockets:
            sock.close()
        self._sockets = []


def _shutdown(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class _WatchedHTTPConnection(urllib3.connection.HTTPConnection):
    def __init__(self, *args, watchdog, **kwargs):
        super().__init__(*args, **kwargs)
        self._watchdog = watchdog

    def _new_conn(self):
        sock = super()._new_conn()
        self._watchdog.watch(sock)
        return sock


class _WatchedHTTPSConnection(urllib3.connection.HTTPSConnection):
    def __init__(self, *args, watchdog, **kwargs):
        super().__init__(*args, **kwargs)
        self._watchdog = watchdog

    def _new_conn(self):
        sock = super()._new_conn()
        self._watchdog.watch(sock)
        return sock


# the lookups of the names (getaddrinfo has no timeout): in threads, so that
# a fetch waits for one until its deadline only; a lookup still running then
# ends by itself (the timeout of the resolver), its thread is free again
_RESOLVER = ThreadPoolExecutor(max_workers=8, thread_name_prefix='linkcheck-dns')


def _resolve_before(host, port, deadline):
    """Return a public address of a host found before the deadline (resolve_public)."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise FetchError(TIMEOUT)
    lookup = _RESOLVER.submit(resolve_public, host, port)
    try:
        return lookup.result(timeout=left)
    except TimeoutError as e:
        lookup.cancel()
        raise FetchError(TIMEOUT) from e


def _open(scheme, host, port, path, deadline, watchdog, image=False):
    """Send a GET to a public address of the host; return the response."""
    address = _resolve_before(host, port, deadline)
    # within the deadline (a thumbnail: 5 s), the connection too: the
    # watchdog only watches a socket once connected
    left = deadline - time.monotonic()
    if left <= 0:
        raise FetchError(TIMEOUT)
    timeout = urllib3.Timeout(connect=min(CONNECT_TIMEOUT, left), read=max(1.0, left))
    if scheme == 'https':
        pool = urllib3.HTTPSConnectionPool(
            address,
            port,
            server_hostname=host,
            assert_hostname=host,
            cert_reqs='CERT_REQUIRED',
            ca_certs=certifi.where(),
            timeout=timeout,
            retries=False,
            watchdog=watchdog,
        )
        pool.ConnectionCls = _WatchedHTTPSConnection
    else:
        pool = urllib3.HTTPConnectionPool(
            address, port, timeout=timeout, retries=False, watchdog=watchdog
        )
        pool.ConnectionCls = _WatchedHTTPConnection
    headers = {
        'Host': host,
        'User-Agent': USER_AGENT,
        'Accept': 'text/html,application/xhtml+xml,*/*;q=0.8',
        'Accept-Language': 'fr,en;q=0.8,*;q=0.5',
        'Accept-Encoding': 'gzip, deflate',
    }
    if image:
        # not compressed: a compressed stream cut short decodes to a part,
        # without an error (_read_whole); images are compressed already
        headers['Accept'] = 'image/*'
        headers['Accept-Encoding'] = 'identity'
    try:
        return pool.urlopen(
            'GET',
            path,
            headers=headers,
            redirect=False,
            retries=False,
            preload_content=False,
            decode_content=True,
        )
    except SSLError as e:
        message = str(e).lower()
        if 'unable to get local issuer' in message or 'first certificate' in message:
            raise FetchError(TLS_CHAIN) from e
        raise FetchError(TLS) from e
    except (ConnectTimeoutError, ReadTimeoutError) as e:
        raise FetchError(TIMEOUT) from e
    except NewConnectionError as e:
        if isinstance(e.__cause__, ConnectionRefusedError) or 'refused' in str(e):
            raise FetchError(REFUSED) from e
        raise FetchError(CONNECTION) from e
    except (ProtocolError, urllib3.exceptions.HTTPError, OSError) as e:
        raise FetchError(CONNECTION) from e


def _read(response, deadline, limit=MAX_BYTES):
    """Return the start of the body (`limit` bytes at most), before the deadline."""
    chunks = []
    size = 0
    try:
        # read1: what came, not 16 KB (kept if the watchdog cuts the rest)
        while size < limit and time.monotonic() <= deadline:
            chunk = response.read1(16 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    except ReadTimeoutError, ProtocolError, urllib3.exceptions.HTTPError, OSError:
        # what was received is enough to see the page
        pass
    finally:
        response.release_conn()
    return b''.join(chunks)[:limit]


def _read_whole(response, deadline, watchdog, limit=MAX_BYTES):
    """Return the whole body (an image), or None: larger than `limit`, or cut."""
    # cut: by the deadline, the watchdog or the connection, before its end
    chunks = []
    size = 0
    complete = False
    try:
        while size <= limit and time.monotonic() <= deadline:
            chunk = response.read1(16 * 1024)
            if not chunk:
                complete = True
                break
            chunks.append(chunk)
            size += len(chunk)
    except ReadTimeoutError, ProtocolError, urllib3.exceptions.HTTPError, OSError:
        complete = False
    finally:
        response.release_conn()
    if not complete or watchdog.fired or size > limit:
        return None
    # compressed though asked not to be (_open): a stream cut short gives a
    # part without an error, so it is refused; else the length sent is that
    # of the body
    encoded = response.headers.get('Content-Encoding', '').strip().lower()
    if encoded not in ('', 'identity'):
        return None
    length = response.headers.get('Content-Length', '')
    if length.isdigit() and int(length) != size:
        return None
    return b''.join(chunks) or None


def _decode(body, content_type):
    match = _CONTENT_CHARSET_RE.search(content_type) or _META_CHARSET_RE.search(
        body[:4096]
    )
    charset = match.group(1) if match else 'utf-8'
    if isinstance(charset, bytes):
        charset = charset.decode('ascii', 'replace')
    try:
        text = body.decode(charset, 'replace')
    except LookupError:
        text = body.decode('utf-8', 'replace')
    # PostgreSQL refuses NUL characters in texts (some sites send some)
    return text.replace('\x00', '')


def page_title(text):
    """Return the title of an HTML page, cleaned (300 characters), or None."""
    match = _TITLE_RE.search(text.encode('utf-8', 'replace'))
    if not match:
        return None
    title = html.unescape(match.group(1).decode('utf-8', 'replace'))
    title = ' '.join(title.split())
    return title[:300] or None


def fetch(url, read_body=True, image=False, timeout=None, allowed=None):
    """Request a URL, following the redirections (each one checked); an Answer."""
    # image: read the body of an image too (the thumbnail of a video,
    # web.videos), whole or not at all; allowed(address): whether an address
    # may be asked, each redirection too (else the error NOT_ALLOWED)
    answer = Answer(url=url)
    # TOTAL_TIMEOUT read now (the tests change it)
    deadline = time.monotonic() + (TOTAL_TIMEOUT if timeout is None else timeout)
    watchdog = _Watchdog(deadline)
    try:
        _fetch(answer, url, read_body, deadline, watchdog, image, allowed)
    finally:
        watchdog.stop()
    return answer


def _fetch(answer, url, read_body, deadline, watchdog, image=False, allowed=None):
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        answer.urls.append(current)
        if allowed is not None and not allowed(current):
            answer.error = NOT_ALLOWED
            return
        try:
            scheme, host, port, path = _target(current)
            response = _open(scheme, host, port, path, deadline, watchdog, image)
        except FetchError as e:
            # the watchdog cut the connection: the deadline is the cause
            answer.error = TIMEOUT if watchdog.fired else e.kind
            return
        if watchdog.fired:
            # cut in the headers: they are incomplete
            response.close()
            answer.error = TIMEOUT
            return
        answer.http_status = response.status
        answer.statuses.append(response.status)
        location = response.headers.get('Location')
        if 300 <= response.status < 400 and location:
            # not read: each connection serves one request only
            response.close()
            current = _redirected(current, location.strip())
            continue
        answer.content_type = response.headers.get('Content-Type', '')
        content_type = answer.content_type.lower()
        # pages, texts (robots.txt) and JSON (what the site of a video says of
        # it, linkcheck.video): not images, PDF...
        if read_body and (
            not content_type
            or content_type.startswith('text/')
            or 'html' in content_type
            or 'json' in content_type
        ):
            answer.text = _decode(_read(response, deadline), answer.content_type)
            if 'html' in content_type or not content_type:
                answer.title = page_title(answer.text)
        elif image and content_type.startswith('image/'):
            answer.body = _read_whole(response, deadline, watchdog)
        else:
            response.release_conn()
        return
    answer.error = TOO_MANY_REDIRECTS
