"""The names of the waypoints and routes, and what the matching needs of them.

- `Names`: the targets of each key, kept in memory by the job between its
  runs; the keys being `full` (a waypoint title), `short` (without its leading
  generic words: "Pointe de la Galise" -> `galise`), `prefixed` (a route title
  with its prefix, the name of its main waypoint) and `route_title` (a route
  title alone). Compact, as the scheduler keeps it (on a VM of 1 GB, with other
  processes): the targets of a key are packed integers; 151 000 keys of
  110 000 targets take about 20 MB on production.
- `Index`: the names, with what a batch of texts needs (`load.batch_index`):
  the targets named (type, waypoint type, titles and route title prefixes by
  language, as tuples of strings shared between them), the places (a point
  per document: its geometry's, or its centroid) and the associations between
  the documents of the batch and the targets around them.
"""

import functools
import math
import re
import sys
from array import array

from c2corg_api.linksuggest.names import (
    FEATURE_NOUNS,
    GENERIC_KEYS,
    GENERIC_ROUTE_TITLE_RE,
    MAX_KEY_WORDS,
    MIN_KEY_CHARS,
    ROUTE_NOUNS,
    ROUTE_TITLE_PLACE_RE,
    key_variants,
    name_key,
)
from c2corg_api.partners import places

# when a target has the same key twice, the variant kept
_RANK = {'full': 0, 'prefixed': 0, 'route_title': 1, 'short': 2}
_GENERIC = GENERIC_KEYS | set(places._GENERIC.split())
_ARTICLE_RE = re.compile(r'^(la|le|les|l|el|il|lo|els|die|der|das) ')


def _pairs(names):
    """Return {lang: name} as a flat tuple, sorted (lang, name, lang, name...).

    A tuple of strings shared between the targets (a dict per target would
    take 3 times as much).
    """
    items = sorted((names or {}).items())
    return tuple(sys.intern(x) for lang, name in items for x in (lang, name))


class Target:
    """A waypoint or route, as the index knows it."""

    __slots__ = ('_prefixes', '_titles', 'doc_type', 'waypoint_type')

    def __init__(self, doc_type, titles=None, prefixes=None, waypoint_type=None):
        self.doc_type = doc_type
        self._titles = _pairs(titles)  # {lang: title}
        self._prefixes = _pairs(prefixes)  # {lang: route title prefix}
        self.waypoint_type = waypoint_type and sys.intern(waypoint_type)

    @property
    def titles(self):
        return dict(zip(self._titles[::2], self._titles[1::2], strict=True))

    @property
    def prefixes(self):
        return dict(zip(self._prefixes[::2], self._prefixes[1::2], strict=True))

    def title(self, lang):
        """Return the title in a language (None without one)."""
        for i in range(0, len(self._titles), 2):
            if self._titles[i] == lang:
                return self._titles[i + 1]
        return None

    def __eq__(self, other):
        if not isinstance(other, Target):
            return NotImplemented
        return (self.doc_type, self.waypoint_type, self._titles, self._prefixes) == (
            other.doc_type,
            other.waypoint_type,
            other._titles,
            other._prefixes,
        )

    __hash__ = None

    def __repr__(self):
        return (
            f'Target({self.doc_type!r}, {self.titles!r}, {self.prefixes!r}, '
            f'waypoint_type={self.waypoint_type!r})'
        )


@functools.lru_cache(maxsize=4096)
def title_key(title):
    """Return the key of a title (cached: the matching asks for the same often)."""
    return name_key(title)


def target_names(target):
    """Return the names of a target: [(key, variant)].

    Before the variants of spelling.
    """
    result = []
    for lang, title in target.titles.items():
        if target.doc_type != 'r':
            result.append((name_key(title), 'full'))
            continue
        prefix = target.prefixes.get(lang)
        if prefix:
            result.append((name_key(f'{prefix} {title}'), 'prefixed'))
        key = name_key(title)
        bare = _ARTICLE_RE.sub('', key)
        first = bare.split()[0] if bare else ''
        # a route named as its waypoint: "Cap Canaille - Belvedere : Canaille"
        in_prefix = bool(prefix) and f' {bare} ' in f' {name_key(prefix)} '
        if (
            key
            and not GENERIC_ROUTE_TITLE_RE.match(key)
            and not ROUTE_TITLE_PLACE_RE.match(key)
            and not (first in FEATURE_NOUNS and first not in ROUTE_NOUNS)
            and not in_prefix
        ):
            result.append((key, 'route_title'))
    return result


def target_keys(target):
    """Return the keys of a target: {key: variant}, spelling variants included."""
    entries = []
    for key, variant in target_names(target):
        entries.append((key, variant))
        entries += [(k, variant) for k in key_variants(key)]
        if variant == 'full':
            short = re.sub(places._PREFIX, '', key)
            if short and short != key:
                entries.append((short, 'short'))
    result = {}
    for key, variant in entries:
        words = key.split()
        if len(key.replace(' ', '')) < MIN_KEY_CHARS or len(words) > MAX_KEY_WORDS:
            continue
        if all(w in _GENERIC for w in words):
            continue
        known = result.get(key)
        if known is None or _RANK[variant] < _RANK[known]:
            result[key] = variant
    return result


def distance_km(points, target_point):
    """Return the smallest distance in km between a target and the points.

    The points are in Web Mercator, the distance scaled to the latitude.
    """
    if not points or target_point is None:
        return None
    best = min(math.dist(p, target_point) for p in points)
    # Web Mercator stretches distances by 1/cos(latitude)
    lat = math.degrees(2 * math.atan(math.exp(target_point[1] / 6378137)) - math.pi / 2)
    return best * math.cos(math.radians(lat)) / 1000


# the variants, packed with the target id in the keys: id * 4 + code
_VARIANTS = ('full', 'short', 'prefixed', 'route_title')
_CODES = {v: i for i, v in enumerate(_VARIANTS)}
_WAYPOINT_CODES = (_CODES['full'], _CODES['short'])
# the ids of the associations (documents ids fit in 32 bits)
_IDS = 'i'


def _unpack(packed):
    """Return [(id, variant code)] of the targets of a key."""
    if isinstance(packed, int):
        packed = (packed,)
    return [(p >> 2, p & 3) for p in packed]


def _pack(entries):
    """Pack [(id, variant code)]: an int for one target, else a tuple."""
    packed = tuple(i << 2 | code for i, code in entries)
    return packed[0] if len(packed) == 1 else packed


class Names:
    """The targets of each key: what the job keeps in memory between its runs.

    {key: id * 4 + variant code}, or a tuple of them (several targets); about
    20 MB on production. The rest (the targets, places and associations) is
    read for each batch of texts (see `load.batch_index`).
    """

    def __init__(self):
        self.keys = {}

    def __len__(self):
        return len(self.keys)

    def add(self, doc_id, target):
        """Add the keys of a target."""
        for key, variant in target_keys(target).items():
            known = self.keys.get(key)
            entries = _unpack(known) if known is not None else []
            entries.append((doc_id, _CODES[variant]))
            self.keys[sys.intern(key)] = _pack(entries)

    def remove(self, ids, old_targets=None):
        """Remove the keys of targets; return those removed.

        old_targets: {id: Target} as they were indexed, when known (their keys
        are computed, not looked for in all the keys).
        """
        ids = set(ids)
        old_targets = old_targets or {}
        if ids <= old_targets.keys():
            keys = {k for i in ids for k in target_keys(old_targets[i])}
        else:
            keys = {
                k for k, p in self.keys.items() if any(e[0] in ids for e in _unpack(p))
            }
        for key in keys:
            rest = [e for e in _unpack(self.keys.get(key, ())) if e[0] not in ids]
            if rest:
                self.keys[key] = _pack(rest)
            else:
                self.keys.pop(key, None)
        return keys

    def ids(self, key):
        """Return the ids of the targets of a key (any variant)."""
        packed = self.keys.get(key)
        return () if packed is None else [i for i, _ in _unpack(packed)]

    def candidates(self, key, loaded=None):
        """Return the targets of a key: {id: variant}.

        With `loaded` ({id: variant}), only those ids, with those variants: a
        waypoint left out does not hide the route titles of the key.
        """
        packed = self.keys.get(key)
        if packed is None:
            return {}
        entries = _unpack(packed)
        if loaded is not None:
            entries = [(i, _CODES[loaded[i]]) for i, _ in entries if i in loaded]
        # the key of a waypoint: a route title which is one names the waypoint
        # ("D'Arolla"), not the route
        if any(code in _WAYPOINT_CODES for _, code in entries):
            entries = [e for e in entries if e[1] != _CODES['route_title']]
        # in a fixed order, whatever the order the targets were indexed in: the
        # matching keeps the first of those it ranks the same (a full name
        # before a short one, then the lowest id)
        entries.sort(key=lambda e: (_RANK[_VARIANTS[e[1]]], e[0]))
        return {i: _VARIANTS[code] for i, code in entries}


class Index:
    """The targets by key, their places and associations (see the module).

    The names may be shared with others (`Names`): the job keeps them, and
    builds an index of the documents of each batch of texts around them.
    """

    def __init__(self, names=None):
        self.names = Names() if names is None else names
        self.targets = {}  # {id: Target}
        self.types = {}  # {id: type} of the documents analysed and the targets
        self._points = {}  # {id: complex(x, y)}
        self._assoc = {}  # {id: array of ids}
        self._keys = {}  # {id: keys of the target loaded}, computed when asked
        # {masked text: [span]}: the names found in the texts of a batch,
        # looked for once (see `matching.spans`)
        self.spans = {}

    @property
    def index(self):
        """The keys: {key: packed targets} (see `Names`)."""
        return self.names.keys

    def __len__(self):
        return len(self.targets)

    def update_target(self, doc_id, target):
        """Add, replace or (target None) remove a target, with its keys."""
        old = self.targets.pop(doc_id, None)
        if old is not None:
            self.names.remove({doc_id}, {doc_id: old})
        if target is None:
            return
        self.set_target(doc_id, target)
        self.names.add(doc_id, target)

    def set_target(self, doc_id, target):
        """Set a target, not its keys (already in the names)."""
        self.targets[doc_id] = target
        self.types[doc_id] = target.doc_type
        self._keys.pop(doc_id, None)

    def set_document(self, doc_id, doc_type, point, associated):
        """Set the type, place and associations of a document (None type: removed)."""
        for other in self._assoc.pop(doc_id, ()):
            ids = self._assoc.get(other)
            if ids is not None:
                rest = array(_IDS, (i for i in ids if i != doc_id))
                if rest:
                    self._assoc[other] = rest
                else:
                    del self._assoc[other]
        self._points.pop(doc_id, None)
        self.types.pop(doc_id, None)
        if doc_type is None:
            return
        self.types[doc_id] = doc_type
        if point is not None:
            self._points[doc_id] = complex(*point)
        others = sorted({o for o in associated if o != doc_id})
        if others:
            self._assoc[doc_id] = array(_IDS, others)
        for other in others:
            ids = self._assoc.get(other)
            if ids is None:
                self._assoc[other] = array(_IDS, (doc_id,))
            elif doc_id not in ids:
                ids.append(doc_id)

    def load_associations(self, pairs):
        """Set all the associations at once, from (parent, child) pairs.

        Those with a document of the index at one end at least, as
        `set_document` would for each document.
        """
        assoc = {}
        for a, b in pairs:
            if a == b or (a not in self.types and b not in self.types):
                continue
            for one, other in ((a, b), (b, a)):
                ids = assoc.get(one)
                if ids is None:
                    assoc[one] = array(_IDS, (other,))
                else:
                    ids.append(other)
        for doc_id, ids in assoc.items():
            if len(ids) > 1:
                assoc[doc_id] = array(_IDS, sorted(set(ids)))
        self._assoc = assoc

    def point(self, doc_id):
        """Return the place of a document: (x, y), or None."""
        p = self._points.get(doc_id)
        return None if p is None else (p.real, p.imag)

    def associated(self, doc_id):
        """Return the ids associated with a document."""
        return self._assoc.get(doc_id, ())

    def candidates(self, key):
        """Return the targets of a key loaded in the index: {id: variant}.

        The names are the job's, loaded at its start: a target merged,
        deleted or renamed since is still in them (until the next run sees it).
        Only the targets loaded with the key in their names are kept, with
        its variant in them, so that the name matched and the place ranked are
        of the same version.
        """
        loaded = {}
        for i in self.names.ids(key):
            variant = self._target_keys(i).get(key)
            if variant is not None:
                loaded[i] = variant
        return self.names.candidates(key, loaded)

    def _target_keys(self, doc_id):
        target = self.targets.get(doc_id)
        if target is None:
            return {}
        keys = self._keys.get(doc_id)
        if keys is None:
            keys = self._keys[doc_id] = target_keys(target)
        return keys

    def neighbours(self, doc_id, hops=2):
        """Return the documents associated with a document: {id: hops}."""
        seen = {doc_id: 0}
        frontier = [doc_id]
        for hop in range(1, hops + 1):
            following = []
            for d in frontier:
                for n in self._assoc.get(d, ()):
                    if n not in seen:
                        seen[n] = hop
                        following.append(n)
            frontier = following
        del seen[doc_id]
        return seen

    def references(self, doc_id, neighbours):
        """Return the points a document is about.

        Its own, or its associated routes' and waypoints'.
        """
        own = self.point(doc_id)
        points = [own] if own is not None else []
        if not points or self.types.get(doc_id) in ('c', 'b'):
            points += [
                self.point(n)
                for n, hop in neighbours.items()
                if hop == 1 and n in self._points and self.types.get(n) in ('w', 'r')
            ]
        return points
