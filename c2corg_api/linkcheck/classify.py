"""What the answer of a URL says about its link (see c2corg_api.linkcheck)."""

import re
import unicodedata
from urllib.parse import urlsplit, urlunsplit

import tldextract

from c2corg_api.linkcheck import fetch as f

# the outcomes of one check
OK = 'ok'
MOVED = 'moved'
OFFSITE = 'offsite'
PARKED = 'parked'
SUSPECT = 'suspect'
FAILURE = 'failure'
# failures too: a page redirected to the home page or to a login page (the
# page linked is not there for readers any more)
HOME = 'home'
LOGIN = 'login'
# a failure too: sent to the page of a hosting platform saying the site is
# no more (a WordPress site deleted...)
CLOSED = 'closed'
FAILURES = (FAILURE, HOME, LOGIN, CLOSED)
# a link to a file of the computer of the writer (http://file:///C:/...,
# http://c:/...): no page of the web, dead at once, without a request
LOCAL_FILE = 'local_file'
# a link with its scheme written twice (http://http://..., http://https//...):
# no host to ask, dead at once, without a request
MALFORMED = 'malformed'
UNUSABLE = (LOCAL_FILE, MALFORMED)
INCONCLUSIVE = 'inconclusive'
BLOCKED = 'blocked'
# why a page is suspect (kept as the error of its check): its title has
# nothing in common with the one of reference, or a spam word appeared in it
TITLE_CHANGED = 'title_changed'
SPAM_TITLE = 'spam_title'

# errors that say the page is not there (counted, dead after a few)
_FAILURE_ERRORS = {f.DNS, f.PRIVATE, f.REFUSED, f.TLS}
# answers that say the page is not there
_FAILURE_STATUSES = {404, 410}
# an answer asking for a password: the page is not there for readers
_LOGIN_STATUSES = {401}

# the Public Suffix List of the package (no download), with the private
# suffixes: two blogs on blogspot.com are two sites. No disk cache: the
# snapshot is read in memory, and a cache (~/.cache/python-tldextract) left
# by a command run as root locked the API (www-data) out: 500 on every call
_extract = tldextract.TLDExtract(
    cache_dir=None, suffix_list_urls=(), include_psl_private_domains=True
)

# hosts whose links redirect to another site by design
SHORTENERS = {
    'bit.ly',
    'goo.gl',
    'maps.app.goo.gl',
    't.co',
    'tinyurl.com',
    'ow.ly',
    'is.gd',
    'youtu.be',
    'urlz.fr',
}

# a page offering the domain for sale, or parked by a parking service
_PARKED_RE = re.compile(
    r'this domain (?:name )?(?:is|may be) for sale'
    r'|buy this domain'
    r'|domain (?:name )?(?:is )?for sale'
    r'|this domain has expired'
    r'|ce (?:nom de )?domaine (?:est|peut être) à vendre'
    r'|diese domain (?:steht zum verkauf|kaufen|ist zu verkaufen)'
    r'|questo dominio è in vendita'
    r'|este dominio (?:está|puede estar) en venta'
    r'|\b(?:sedoparking|parkingcrew|bodis|afternic|hugedomains|domainmarket'
    r'|undeveloped|dan)\.(?:com|net)\b',
    re.IGNORECASE,
)

# a title saying the page does not exist (served with a 200)
_NOT_FOUND_TITLE_RE = re.compile(
    r'\b(?:404|page not found|not found|page introuvable|page non trouvée'
    r'|page inexistante|seite nicht gefunden|pagina non trovata'
    r'|página no encontrada)\b',
    re.IGNORECASE,
)

# a title about something else than mountains: the domain was taken over
_SPAM_TITLE_RE = re.compile(
    r'\b(?:casinos?|poker|betting|paris sportifs|scommesse|apuestas|viagra'
    r'|cialis|porn\w*|xxx|escorts?|payday|loans?|crypto\w*|bitcoin|replica'
    r'|pharmacy|jackpot|bonus sans dépôt)\b',
    re.IGNORECASE,
)


# the last segments of the path of a home page: /, /fr/, /it/home, /accueil...
_HOME_SEGMENTS = {
    'home',
    'accueil',
    'start',
    'startseite',
    'inicio',
    'index',
    'index.html',
    'index.htm',
    'index.php',
    'default.asp',
    'default.aspx',
}
_LANG_SEGMENT_RE = re.compile(r'^[a-z]{2}(?:[-_][a-z]{2})?$', re.IGNORECASE)

# a login page
_LOGIN_RE = re.compile(
    r'log-?in|sign-?in|connexion|identification|anmeld|accedi|wp-login|/auth\b'
    r'|/account\b',
    re.IGNORECASE,
)


# the pages of the hosting platforms saying that a site does not exist (any more)
_CLOSED_SITE_RE = re.compile(
    r'^https?://(?:[\w-]+\.)*wordpress\.com/typo/'
    r'|^https?://(?:[\w-]+\.)*wix\.com/[\w/-]*(?:site-not-found|sitenotfound)'
    r'|^https?://(?:[\w-]+\.)*over-blog\.com/[\w/-]*(?:blog-ferme|closed)',
    re.IGNORECASE,
)


def is_local_file(url):
    """Tell whether a URL points to a file of a computer, not to the web."""
    # http://file:///C:/... (a file:// URL pasted after http://) or a drive
    # letter as the host (http://c:/...)
    host = urlsplit(url).hostname or ''
    return host == 'file' or (len(host) == 1 and host.isalpha())


def unusable(url):
    """Return LOCAL_FILE or MALFORMED for a URL no request can check, or None."""
    if is_local_file(url):
        return LOCAL_FILE
    if (urlsplit(url).hostname or '') in ('http', 'https'):
        return MALFORMED
    return None


def _segments(url):
    return [s for s in urlsplit(url).path.split('/') if s]


def is_home(url):
    """Tell whether a URL is a home page: no query, a path such as /fr/home."""
    if urlsplit(url).query:
        return False
    segments = [s.lower() for s in _segments(url)]
    if segments and _LANG_SEGMENT_RE.match(segments[0]):
        segments = segments[1:]
    return not segments or segments == [segments[0]] and segments[0] in _HOME_SEGMENTS


def _login(url):
    """Tell whether an address is the one of a login page."""
    # not by its #fragment (#login-help, or one a redirection kept: /new#login),
    # unless the fragment is the route of an app (#/login, #!/signin)
    parts = urlsplit(url)
    if not parts.fragment.startswith(('/', '!')):
        url = urlunsplit(parts._replace(fragment=''))
    return bool(_LOGIN_RE.search(url))


def _redirected_away(url, final_url):
    """Return HOME or LOGIN when a link was sent there instead of its page."""
    # a link to a home page or a login page may lead to one
    if _login(final_url) and not _login(url):
        return LOGIN
    if is_home(final_url) and not is_home(url):
        return HOME
    return None


def site(host):
    """Return the registrable domain of a host (example.co.uk)."""
    # an unknown suffix: its last two labels
    extracted = _extract(host)
    return extracted.top_domain_under_public_suffix or '.'.join(host.split('.')[-2:])


# a blog of Blogger under the domain of a country (x.blogspot.fr, x.blogspot.co.ke)
_BLOGSPOT_RE = re.compile(r'\.blogspot\.[a-z]{2,3}(?:\.[a-z]{2})?$')


def same_site(host, other):
    """Tell whether two hosts are the same site: same domain, or same name."""
    # Blogger redirects x.blogspot.<country> to x.blogspot.com
    host = _BLOGSPOT_RE.sub('.blogspot.com', host)
    other = _BLOGSPOT_RE.sub('.blogspot.com', other)
    # google.fr and google.com, x.blogspot.fr and x.blogspot.com: the same
    # organisation (only the last label changed)
    if site(host) == site(other):
        return True
    host, other = host.removeprefix('www.'), other.removeprefix('www.')
    if '.' in host and host.rsplit('.', 1)[0] == other.rsplit('.', 1)[0]:
        return True
    first, second = _extract(host), _extract(other)
    # names under a known suffix only (an unknown one is no domain name)
    return bool(first.suffix and second.suffix) and first.domain == second.domain


def same_page_elsewhere(url, final_url):
    """Tell whether a site moved to another domain kept the path of a page."""
    # fcorpet.free.fr/Denis/x.html -> corpet.net/Denis/x.html: the same page;
    # a home page proves nothing (any site has one)
    segments = _segments(url)
    return (
        bool(segments)
        and segments == _segments(final_url)
        and urlsplit(url).query == urlsplit(final_url).query
        and not is_home(url)
    )


# a topic of the forum of the site: Discourse finds it by its id, and writes
# its address again with the slug of its title of today (/t/123 and
# /t/old-title/123 lead to /t/new-title/123): a topic renamed did not move
FORUM_HOST = 'forum.camptocamp.org'
# /t/<id>[/<post>] or /t/<slug>/<id>[/<post>] (a slug is never only digits)
_TOPIC_ID_RE = re.compile(r'^/t/(?:(\d+)|[^/]+/(\d+))(?:/(\d+))?/?$')


def forum_topic(url):
    """Return the id and post number of a topic of the forum, or None."""
    parts = urlsplit(url)
    if (parts.hostname or '').removeprefix('www.') != FORUM_HOST:
        return None
    found = _TOPIC_ID_RE.match(parts.path)
    if not found:
        return None
    by_id, after_slug, post = found.groups()
    return by_id or after_slug, post


def _comparable(url):
    """Return the URL without what does not change the page (scheme, www., /)."""
    parts = urlsplit(url)
    host = (parts.hostname or '').removeprefix('www.')
    return host, parts.path.rstrip('/'), parts.query


def _words(title):
    text = unicodedata.normalize('NFKD', title.lower())
    text = ''.join(c for c in text if not unicodedata.combining(c))
    return {w for w in re.findall(r'\w+', text) if len(w) >= 3 and not w.isdigit()}


def title_changed(reference, title):
    """Tell whether a title has nothing in common with the one of reference."""
    # both known: a page that was not read up to its title tells nothing
    if not reference or not title:
        return False
    before, now = _words(reference), _words(title)
    return bool(before) and bool(now) and not before & now


def suspect_reason(title, reference):
    """Return why a page with this title is suspect (None: it is not)."""
    if title_changed(reference, title):
        return TITLE_CHANGED
    # a spam word already in the title of reference is no takeover: "Coups de
    # poker dans la face nord" (seen like that at first, or reviewed genuine)
    if _SPAM_TITLE_RE.search(title or '') and not _SPAM_TITLE_RE.search(
        reference or ''
    ):
        return SPAM_TITLE
    return None


def not_found_title(title):
    """Tell whether a title says the page does not exist (a 404 served as 200)."""
    return bool(_NOT_FOUND_TITLE_RE.search(title or ''))


# a video of YouTube that is not there (removed, private, never was): its
# page answers 200 all the same, titled " - YouTube" (the title of the video
# is missing), a title too close to the one of the video for title_changed
_YOUTUBE_HOST_RE = re.compile(r'(?:^|\.)youtube\.com$')
_YOUTUBE_VIDEO_PATH_RE = re.compile(r'^/(?:watch|shorts/|live/|embed/|v/)')
_YOUTUBE_NO_VIDEO_TITLE_RE = re.compile(r'\s*-\s*YouTube\s*')


def missing_youtube_video(final_url, title):
    """Tell whether a page of YouTube is the one of a video that is not there."""
    parts = urlsplit(final_url)
    return (
        bool(_YOUTUBE_HOST_RE.search(parts.hostname or ''))
        and bool(_YOUTUBE_VIDEO_PATH_RE.match(parts.path))
        and bool(_YOUTUBE_NO_VIDEO_TITLE_RE.fullmatch(title or ''))
    )


def parked_page(text):
    """Tell whether a page offers its domain for sale, or is parked."""
    return bool(_PARKED_RE.search(text or ''))


def classify(url, answer, reference_title=None):
    """Return the outcome of an answer (fetch.Answer) for a link to `url`."""
    if answer.error:
        if answer.error in _FAILURE_ERRORS:
            return FAILURE
        if answer.error == f.PORT and len(answer.urls) == 1:
            # not checked: a link to an unusual port
            return BLOCKED
        return INCONCLUSIVE
    status = answer.http_status
    if status in _FAILURE_STATUSES:
        return FAILURE
    if status in _LOGIN_STATUSES:
        return LOGIN
    if status is None or not 200 <= status < 300:
        # 401, 403, 429, 5xx...: the site answers, the page may be there
        return INCONCLUSIVE
    title = answer.title or ''
    if not_found_title(title) or missing_youtube_video(answer.final_url, title):
        return FAILURE
    if parked_page(answer.text):
        return PARKED
    host = urlsplit(url).hostname or ''
    final_host = urlsplit(answer.final_url).hostname or ''
    if answer.final_url != url:
        if _CLOSED_SITE_RE.search(answer.final_url):
            return CLOSED
        # a login page, on the site or elsewhere (a site moved behind one)
        if _login(answer.final_url) and not _login(url):
            return LOGIN
    # a spam title, a page that changed completely: suspect, on another site
    # too (a link reviewed genuine there loses its review)
    if suspect_reason(title, reference_title):
        return SUSPECT
    if host in SHORTENERS:
        # it leads elsewhere by design: what matters is that it leads to a
        # page, not a dead, closed, login or spam one (checked above)
        return OK
    if not same_site(host, final_host) and not same_page_elsewhere(
        url, answer.final_url
    ):
        return OFFSITE
    topic = forum_topic(url)
    if topic and topic == forum_topic(answer.final_url):
        return OK
    if _comparable(answer.final_url) != _comparable(url):
        return _redirected_away(url, answer.final_url) or MOVED
    return OK
