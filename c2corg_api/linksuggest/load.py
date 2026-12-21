"""What the index and the analysis read from the database.

Plain SQL on a SQLAlchemy connection: the full run reads every waypoint and
route (200 000 locales on production) and every text (all the collaborative
documents' for the suggestions, the outings' and accident reports' too for the
capitalization rates), which the ORM would make several times slower.

The documents analysed are the collaborative ones (`SOURCE_TYPES`, without the
personal articles, as `views.document_links.collaborative`); the texts read
for the capitalization rates also include the outings, the accident reports and
the personal articles: they tell how the names are written.
"""

import ctypes
import gc
import hashlib
import itertools
import math

from sqlalchemy import bindparam, text

from c2corg_api.linksuggest import matching
from c2corg_api.linksuggest.index import Index, Names, Target
from c2corg_api.linksuggest.names import (
    FAR_MAX_KM,
    OTHER_TEXT_FIELDS,
    SOURCE_TYPES,
    TARGET_TYPES,
    TEXT_FIELDS,
    WIKILINK_RE,
    mask,
    name_key,
)

# the locales read at once when streaming the texts
BATCH = 2000

_TYPES = tuple(sorted(set(SOURCE_TYPES) | set(TARGET_TYPES)))

# a personal article is not analysed (nor are outings and accident reports)
_COLLABORATIVE = "(d.type <> 'c' or a.article_type = 'collab')"

_TARGETS_SQL = """
    select d.document_id, d.type, l.lang, l.title, rl.title_prefix, w.waypoint_type,
           ST_X(ST_Centroid(coalesce(g.geom, g.geom_detail))),
           ST_Y(ST_Centroid(coalesce(g.geom, g.geom_detail)))
    from guidebook.documents d
    join guidebook.documents_locales l on l.document_id = d.document_id
    left join guidebook.routes_locales rl on rl.id = l.id
    left join guidebook.waypoints w on w.document_id = d.document_id
    left join guidebook.documents_geometries g on g.document_id = d.document_id
    where d.type in :target_types and d.redirects_to is null {ids}
    order by d.document_id
"""

_DOCUMENTS_SQL = """
    select d.document_id, d.type,
           ST_X(ST_Centroid(coalesce(g.geom, g.geom_detail))),
           ST_Y(ST_Centroid(coalesce(g.geom, g.geom_detail)))
    from guidebook.documents d
    left join guidebook.documents_geometries g on g.document_id = d.document_id
    left join guidebook.articles a on a.document_id = d.document_id
    where d.type in :types and d.redirects_to is null
      and (d.type in :target_types or {collaborative}) {ids}
"""

# only the associations the analysis uses: between the documents analysed and
# the targets (212 000 of 2.4 M on production, the others being the outings',
# images'...)
_ASSOCIATIONS_SQL = """
    select s.parent_document_id, s.child_document_id
    from guidebook.associations s
    join guidebook.documents p on p.document_id = s.parent_document_id
    join guidebook.documents c on c.document_id = s.child_document_id
    where p.type in :types and c.type in :types
      and p.redirects_to is null and c.redirects_to is null {ids}
"""


def _ids_filter(column, ids):
    return f'and {column} in :ids' if ids is not None else ''


def _params(ids=None, **params):
    params.setdefault('types', _TYPES)
    params.setdefault('target_types', TARGET_TYPES)
    if ids is not None:
        params['ids'] = list(ids)
    return params


def _bind(sql, ids):
    names = [n for n in ('types', 'target_types') if f':{n} ' in sql or f':{n})' in sql]
    if ids is not None:
        names.append('ids')
    return text(sql).bindparams(*(bindparam(n, expanding=True) for n in names))


def iter_targets(conn, ids=None):
    """Yield (id, Target, point) of the waypoints and routes (all, or `ids`).

    Streamed: each target built at its last row.
    """
    if ids is not None and not ids:
        return
    sql = _TARGETS_SQL.format(ids=_ids_filter('d.document_id', ids))
    rows = _stream(conn, _bind(sql, ids), _params(ids))
    current, doc_type, waypoint_type, point, titles, prefixes = (None,) * 4 + ({}, {})
    for row in itertools.chain(rows, [(None,) * 8]):
        if row[0] != current:
            if current is not None:
                target = Target(doc_type, titles, prefixes, waypoint_type=waypoint_type)
                yield current, target, point
            current, doc_type, _, _, _, waypoint_type, x, y = row
            point = (x, y) if x is not None else None
            titles, prefixes = {}, {}
        lang, title, prefix = row[2:5]
        if lang is not None:
            titles[lang] = title
        if prefix:
            prefixes[lang] = prefix


def read_targets(conn, ids=None):
    """Return {id: Target} of the waypoints and routes (all of them, or `ids`)."""
    return {doc_id: target for doc_id, target, _ in iter_targets(conn, ids)}


def read_documents(conn, ids=None):
    """Return {id: (type, point)} of the targets and the documents analysed.

    The point is the centroid of the geometry (None without one). A document of
    `ids` missing from the result was deleted, merged or is not analysed.
    """
    if ids is not None and not ids:
        return {}
    sql = _DOCUMENTS_SQL.format(
        collaborative=_COLLABORATIVE, ids=_ids_filter('d.document_id', ids)
    )
    return {
        doc_id: (doc_type, (x, y) if x is not None else None)
        for doc_id, doc_type, x, y in conn.execute(_bind(sql, ids), _params(ids))
    }


def read_associations(conn, ids):
    """Return the associations of documents (None: all): [(parent, child)]."""
    if ids is not None and not ids:
        return []
    ids_filter = (
        'and (s.parent_document_id in :ids or s.child_document_id in :ids)'
        if ids is not None
        else ''
    )
    sql = _ASSOCIATIONS_SQL.format(ids=ids_filter)
    return conn.execute(_bind(sql, ids), _params(ids)).all()


def _stream(conn, statement, params):
    """Yield the rows of a query read in chunks, not all at once."""
    yield from conn.execute(statement, params, execution_options={'yield_per': 5000})


def load_names(conn):
    """Read every target: return the names (`Names`) and {id: signature}.

    What the job keeps between its runs; the rest is read for each batch of
    texts (`batch_index`).
    """
    names, signatures = Names(), {}
    for doc_id, target, point in iter_targets(conn):
        names.add(doc_id, target)
        signatures[doc_id] = signature(target, point)
    release_memory()
    return names, signatures


def batch_index(conn, names, locales):
    """Build the index of a batch of locales: [(id, type, lang, version, fields)].

    The documents of the locales and those around them (associated, 2 hops),
    the targets their texts name (found once here: `Index.spans`), with their
    places and associations; the names are the job's (`Names`).
    """
    index = Index(names)
    ids = {locale[0] for locale in locales}
    named = set()
    for *_, fields in locales:
        for written in fields.values():
            if not written:
                continue
            masked = mask(written)
            if masked not in index.spans:
                found = list(matching.spans(index, masked))
                index.spans[masked] = found
                for span in found:
                    named.update(names.ids(span[2]))
            # the words of the links (another document of the same name)
            for m in WIKILINK_RE.finditer(written):
                named.update(names.ids(name_key(m.group('label'))))
    # the documents associated (1 hop), and theirs (2 hops)
    pairs = list(read_associations(conn, ids))
    around = {d for pair in pairs for d in pair} - ids
    pairs += read_associations(conn, around)
    everyone = ids | around | {d for pair in pairs for d in pair} | named
    for doc_id, (doc_type, point) in read_documents(conn, everyone).items():
        index.set_document(doc_id, doc_type, point, ())
    index.load_associations(pairs)
    for doc_id, target in read_targets(conn, ids | around | named).items():
        index.set_target(doc_id, target)
    return index


def load_index(conn):
    """Build the index of all the targets, places and associations at once.

    For the scripts (`scripts/link-suggestions`), on a machine with memory to
    spare: the job builds one for each batch of texts (`batch_index`).
    """
    index = Index()
    for doc_id, (doc_type, point) in read_documents(conn).items():
        index.set_document(doc_id, doc_type, point, ())
    index.load_associations(read_associations(conn, None))
    for doc_id, target in read_targets(conn).items():
        index.update_target(doc_id, target)
    return index


# the targets within FAR_MAX_KM of these points (EPSG:3857); the point of a
# route without one is the centroid of its track, as in _TARGETS_SQL
_NEAR_SQL = """
    select d.document_id
    from guidebook.documents d
    join guidebook.documents_geometries g on g.document_id = d.document_id
    where d.type in :target_types and d.redirects_to is null
      and (ST_DWithin(g.geom, ST_GeomFromText(:points, 3857), :radius)
           or (g.geom is null
               and ST_DWithin(
                   ST_Centroid(g.geom_detail), ST_GeomFromText(:points, 3857), :radius
               )))
"""

# the points a call searches around: those closer than this to another one
# are searched once, and so many at most (an article or a book associated
# with many routes, a large area)
POINTS_MERGE_KM = 5
POINTS_MAX = 10


def _mercator_scale(point):
    """Return how much Web Mercator stretches the distances at a point."""
    lat = 2 * math.atan(math.exp(point[1] / 6378137)) - math.pi / 2
    return 1 / math.cos(lat)


def _merged(points):
    """Return the points, without those close to one kept before; POINTS_MAX at most."""
    kept = []
    for point in points:
        if len(kept) >= POINTS_MAX:
            break
        limit = POINTS_MERGE_KM * 1000 * _mercator_scale(point)
        if all(math.dist(point, other) > limit for other in kept):
            kept.append(point)
    return kept


def read_near_targets(conn, points):
    """Return the ids of the waypoints and routes within FAR_MAX_KM of the points."""
    points = _merged([p for p in points if p is not None])
    if not points:
        return set()
    # the radius in Web Mercator units, at the point the farthest from the
    # equator, widened by the merge distance so that the targets near a point
    # merged into another are read too: the matching measures the real
    # distances again
    km = FAR_MAX_KM + POINTS_MERGE_KM
    radius = km * 1000 * max(_mercator_scale(p) for p in points)
    wkt = 'MULTIPOINT(' + ', '.join(f'({x} {y})' for x, y in points) + ')'
    statement = text(_NEAR_SQL).bindparams(bindparam('target_types', expanding=True))
    rows = conn.execute(
        statement, {'target_types': TARGET_TYPES, 'points': wkt, 'radius': radius}
    )
    return {doc_id for (doc_id,) in rows}


def call_index(conn, document_id, doc_type, point, associations):
    """Build the index of one text being edited (the match route), keeping nothing.

    The targets associated with the document (`associations`, the editor's,
    saved or not) and with them (2 hops, as the job), and those within
    FAR_MAX_KM of the document's point or of its associated waypoints and
    routes. `document_id` is 0 for a document being created.
    """
    hop1 = {a for a in associations if a != document_id}
    # the associations of the document are the editor's: not those saved
    pairs = [(document_id, a) for a in hop1]
    pairs += [p for p in read_associations(conn, hop1) if document_id not in p]
    around = {d for pair in pairs for d in pair} - {document_id}
    documents = read_documents(conn, around)
    points = [point] + [
        documents[a][1]
        for a in hop1
        if a in documents and documents[a][0] in TARGET_TYPES
    ]
    near = read_near_targets(conn, points) - {document_id}
    documents.update(read_documents(conn, near - documents.keys()))
    index = Index()
    index.set_document(document_id, doc_type, point, ())
    for doc_id, (other_type, other_point) in documents.items():
        index.set_document(doc_id, other_type, other_point, ())
    index.load_associations(pairs)
    for doc_id, target in read_targets(conn, around | near).items():
        index.update_target(doc_id, target)
    return index


def release_memory():
    """Give the memory freed back to the system (glibc keeps it otherwise)."""
    gc.collect()
    try:
        ctypes.CDLL('libc.so.6').malloc_trim(0)
    except OSError, AttributeError:  # not glibc
        pass


def signature(target, point=None):
    """Return a hash of what the matching uses of a target (a signed 64-bit integer).

    Compared with the one stored at the last run, it tells the targets renamed
    or moved, whose mentions are to be looked for again.
    """
    parts = [target.doc_type, target.waypoint_type or '']
    parts += [f'{lang}={title}' for lang, title in sorted(target.titles.items())]
    parts += [f'{lang}>{p}' for lang, p in sorted(target.prefixes.items())]
    if point is not None:
        # moved by more than ~100 m
        parts.append(f'{round(point[0], -2):.0f},{round(point[1], -2):.0f}')
    digest = hashlib.blake2b('\n'.join(parts).encode(), digest_size=8).digest()
    return int.from_bytes(digest, 'big', signed=True)


def _fields_sql(tables):
    """Return the json_build_object arguments and the joins of the text fields."""
    selects, joins = [], []
    for table, fields in tables.items():
        alias = 'l' if table == 'documents_locales' else table
        selects += [f"'{f}', {alias}.{f}" for f in fields]
        if table != 'documents_locales':
            joins.append(f'left join guidebook.{table} on {table}.id = l.id')
    return ', '.join(selects), ' '.join(joins)


def read_locales(conn, ids=None, batch=BATCH):
    """Yield (id, type, lang, version, {field: text}) of the documents analysed.

    All of them (in batches of `batch` locales, by id), or those of `ids`.
    """
    if ids is not None and not ids:
        return
    selects, joins = _fields_sql(TEXT_FIELDS)
    sql = f"""
        select d.document_id, d.type, l.lang, l.version,
               json_build_object({selects})
        from guidebook.documents d
        join guidebook.documents_locales l on l.document_id = d.document_id
        left join guidebook.articles a on a.document_id = d.document_id
        {joins}
        where d.type in :source_types and d.redirects_to is null
          and {_COLLABORATIVE} and d.document_id > :after {{ids}}
        order by d.document_id, l.lang
        limit :batch
    """  # nosec B608: the tables and fields are constants
    sql = sql.format(ids=_ids_filter('d.document_id', ids))
    statement = text(sql).bindparams(bindparam('source_types', expanding=True))
    if ids is not None:
        statement = statement.bindparams(bindparam('ids', expanding=True))
    params = {'source_types': SOURCE_TYPES, 'batch': batch}
    if ids is not None:
        params['ids'] = list(ids)
    yield from _batches(conn, statement, params, batch)


def _batches(conn, statement, params, batch):
    """Run a query by documents, from the first id; yield its rows, texts cleaned."""
    after = 0
    while True:
        size = batch
        while True:
            rows = conn.execute(
                statement, {**params, 'after': after, 'batch': size}
            ).all()
            if len(rows) < size:
                # the end: the last document is whole
                full = rows
                break
            # the last document may be cut by the limit: read again in the next
            # batch, or in a larger one when it is the only one
            last = rows[-1][0]
            full = [r for r in rows if r[0] != last]
            if full:
                break
            size *= 2
        if not full:
            return
        for row in full:
            yield (*row[:-1], {k: v for k, v in row[-1].items() if v})
        if len(rows) < size:
            return
        after = full[-1][0]


def read_all_texts(conn, batch=BATCH):
    """Yield {field: text} of every locale with texts.

    The documents analysed, the outings, the accident reports and the personal
    articles.

    For the capitalization rates (see `matching.count_capitalized`).
    """
    for *_, fields in read_locales(conn, batch=batch):
        yield fields
    # the personal articles: the fields of the documents analysed
    selects, joins = _fields_sql(
        {'documents_locales': TEXT_FIELDS['documents_locales']}
    )
    personal = text(
        f"""
        select d.document_id, json_build_object({selects})
        from guidebook.documents d
        join guidebook.documents_locales l on l.document_id = d.document_id
        join guidebook.articles a on a.document_id = d.document_id
        where d.type = 'c' and d.redirects_to is null
          and a.article_type <> 'collab' and d.document_id > :after
        order by d.document_id, l.lang
        limit :batch
        """  # nosec B608: constants
    )
    for *_, fields in _batches(conn, personal, {'batch': batch}, batch):
        yield fields
    for table, fields in OTHER_TEXT_FIELDS.items():
        doc_type = 'o' if table == 'outings_locales' else 'x'
        selects, joins = _fields_sql(
            {'documents_locales': ('summary', 'description'), table: fields}
        )
        statement = text(
            f"""
            select d.document_id, json_build_object({selects})
            from guidebook.documents d
            join guidebook.documents_locales l on l.document_id = d.document_id
            {joins}
            where d.type = :doc_type and d.redirects_to is null
              and d.document_id > :after
            order by d.document_id, l.lang
            limit :batch
            """  # nosec B608: constants
        )
        params = {'doc_type': doc_type, 'batch': batch}
        for *_, texts in _batches(conn, statement, params, batch):
            yield texts
