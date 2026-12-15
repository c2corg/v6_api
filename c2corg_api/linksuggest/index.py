"""The index of the names of the waypoints and routes, with what the matching needs.

Built once by the job and kept in memory: the runs update it target by target
(see `update_target`). Holds:

- the targets (waypoints and routes): type, waypoint type, titles and route
  title prefixes by language;
- the places (a point per document: its geometry's, or its centroid) of the
  targets and of the documents analysed;
- the associations between the documents analysed and the targets (not the
  outings', images'...: 212 000 of 2.4 M on production);
- the keys: {key: {target: variant}}, the variants being `full` (a waypoint
  title), `short` (without its leading generic words: "Pointe de la Galise" ->
  `galise`), `prefixed` (a route title with its prefix, the name of its main
  waypoint) and `route_title` (a route title alone).
"""

import collections
import math
import re
from dataclasses import dataclass, field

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


@dataclass
class Target:
    """A waypoint or route, as the index knows it."""

    doc_type: str
    titles: dict = field(default_factory=dict)  # {lang: title}
    prefixes: dict = field(default_factory=dict)  # {lang: route title prefix}
    waypoint_type: str | None = None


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


class Index:
    """The targets by key, their places and associations (see the module)."""

    def __init__(self):
        self.targets = {}  # {id: Target}
        self.index = collections.defaultdict(dict)  # {key: {id: variant}}
        self.keys_of = {}  # {id: {key: variant}}
        # the keys of the waypoints: a route title which is one names the
        # waypoint ("D'Arolla"), not the route
        self.waypoint_keys = collections.Counter()
        self.lang_keys = {}  # {id: {lang: key of its title}}
        self.types = {}  # {id: type} of the documents analysed and the targets
        self.points = {}  # {id: (x, y)}
        self.assoc = collections.defaultdict(set)  # {id: {id}}

    def __len__(self):
        return len(self.targets)

    def update_target(self, doc_id, target):
        """Add, replace or (target None) remove a target."""
        for key, variant in self.keys_of.pop(doc_id, {}).items():
            docs = self.index.get(key)
            if docs is not None:
                docs.pop(doc_id, None)
                if not docs:
                    del self.index[key]
            if variant in ('full', 'short'):
                self.waypoint_keys[key] -= 1
                if self.waypoint_keys[key] <= 0:
                    del self.waypoint_keys[key]
        self.targets.pop(doc_id, None)
        self.lang_keys.pop(doc_id, None)
        if target is None:
            return
        self.targets[doc_id] = target
        self.types[doc_id] = target.doc_type
        keys = target_keys(target)
        self.keys_of[doc_id] = keys
        for key, variant in keys.items():
            self.index[key][doc_id] = variant
            if variant in ('full', 'short'):
                self.waypoint_keys[key] += 1
        self.lang_keys[doc_id] = {
            lang: name_key(title) for lang, title in target.titles.items()
        }

    def set_document(self, doc_id, doc_type, point, associated):
        """Set the type, place and associations of a document (None type: removed)."""
        for other in self.assoc.pop(doc_id, set()):
            self.assoc[other].discard(doc_id)
            if not self.assoc[other]:
                del self.assoc[other]
        self.points.pop(doc_id, None)
        self.types.pop(doc_id, None)
        if doc_type is None:
            return
        self.types[doc_id] = doc_type
        if point is not None:
            self.points[doc_id] = point
        for other in associated:
            if other != doc_id:
                self.assoc[doc_id].add(other)
                self.assoc[other].add(doc_id)

    def candidates(self, key):
        """Return the targets of a key: {id: variant}."""
        docs = self.index.get(key, {})
        if key in self.waypoint_keys:
            return {d: v for d, v in docs.items() if v != 'route_title'}
        return docs

    def neighbours(self, doc_id, hops=2):
        """Return the documents associated with a document: {id: hops}."""
        seen = {doc_id: 0}
        frontier = [doc_id]
        for hop in range(1, hops + 1):
            following = []
            for d in frontier:
                for n in self.assoc.get(d, ()):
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
        points = [self.points[doc_id]] if doc_id in self.points else []
        if not points or self.types.get(doc_id) in ('c', 'b'):
            points += [
                self.points[n]
                for n, hop in neighbours.items()
                if hop == 1 and n in self.points and self.types.get(n) in ('w', 'r')
            ]
        return points
