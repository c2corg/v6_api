import collections.abc
import datetime
import json
import logging
import math
import re

from geoalchemy2 import WKBElement
from sqlalchemy.inspection import inspect
from sqlalchemy.sql.functions import func

from c2corg_api.ext.wkb import geojson_from_wkbelement
from c2corg_api.httpexceptions import (
    HTTPNotModified,
)
from c2corg_api.models import DBSession
from c2corg_api.models.common.attributes import langs_priority
from c2corg_api.models.document import DocumentGeometry
from c2corg_api.models.document_history import get_creators
from c2corg_api.models.outing import OUTING_TYPE
from c2corg_api.models.route import ROUTE_TYPE
from c2corg_api.models.user import AccountNotValidated as AccountNotValidated
from c2corg_api.views.markdown import cook, credited_fields

log = logging.getLogger(__name__)

# Origins used when no `cors.allowed_origins` setting is provided (e.g. a
# local dev. server started without going through `make load-env`).
DEFAULT_CORS_ORIGINS = ('http://localhost:6553',)

# NB: `origins` is deliberately not "*". The CORS support (web.cors) allows
# requests carrying the `Authorization` header (used here for JWT bearer
# tokens) to be echoed back with `Access-Control-Allow-Origin` set to the
# requesting origin whenever it matches an allowed entry; with a wildcard,
# *any* website would be allowed to make credentialed cross-origin calls
# to this API on behalf of a logged-in user. `configure_cors_policy` below
# overrides this dict (in place) with the origins configured in the ini
# settings.
cors_policy = dict(headers=('Content-Type'), origins=DEFAULT_CORS_ORIGINS)


def configure_cors_policy(settings):
    """
    Configure the CORS origins allowed to call the API.

    Reads the `cors.allowed_origins` setting (a space separated list of
    origins, see common.ini.in). web.cors reads the origins of the
    `cors_policy` dict for each request.
    """
    raw_origins = settings.get('cors.allowed_origins') or ''
    tokens = raw_origins.split()

    if '*' in tokens:
        log.warning(
            'Ignoring "*" in the "cors.allowed_origins" setting: a '
            'wildcard would let any website make authenticated '
            'cross-origin requests to this API; list explicit origins '
            'instead.'
        )

    origins = tuple(
        token.strip() for token in tokens if token.strip() and token.strip() != '*'
    )

    if not origins:
        log.warning(
            'No (valid) "cors.allowed_origins" setting found, falling '
            'back to the default origins: %s',
            ', '.join(DEFAULT_CORS_ORIGINS),
        )
        # reset, not keep: the origins of a previous configuration would otherwise stay
        cors_policy['origins'] = DEFAULT_CORS_ORIGINS
        return

    cors_policy['origins'] = origins
    log.info('CORS allowed origins: %s', ', '.join(origins))


def invalid_json_body(request):
    """Return the error of the invalid JSON body of a request, or None."""
    content_type = request.content_type or ''
    if not request.body or not re.match(r'^application/(.*?)json$', content_type):
        return None
    try:
        json.loads(request.body.decode(request.charset or 'utf-8'))
    except ValueError as e:
        return e
    return None


def to_json_dict(
    obj,
    schema,
    with_special_locales_attrs=False,
    with_special_geometry_attrs=False,
    cook_locale=False,
):
    obj_dict = serialize(schema.dictify(obj))
    # manually copy certain attributes that were set on the object (it would be
    # cleaner to add the field to the schema, but ColanderAlchemy doesn't like
    # it because it's not a real column)
    special_attributes = [
        'available_langs',
        'associations',
        'maps',
        'areas',
        'author',
        'protected',
        'type',
        'name',
        'forum_username',
        'creator',
        'img_count',
        'hut_category',
        # the harvested restrictions of a take-off or landing (#2806)
        'restrictions',
    ]
    for attr in special_attributes:
        if hasattr(obj, attr):
            obj_dict[attr] = getattr(obj, attr)

    locale_special_attributes = ['topic_id']
    if with_special_locales_attrs and hasattr(obj, 'locales'):
        for i in range(0, len(obj.locales)):
            locale = obj.locales[i]
            locale_dict = obj_dict['locales'][i]
            for attr in locale_special_attributes:
                if hasattr(locale, attr):
                    locale_dict[attr] = getattr(locale, attr)

    if cook_locale:
        obj_dict['cooked'] = cook(obj_dict['locales'][0])
        # the address fields (the site of a hut...): whether the search
        # engines may credit their link, as for the links of the texts
        obj_dict.update(credited_fields(obj_dict, getattr(obj, 'type', None)))

    if with_special_geometry_attrs and obj.type in (ROUTE_TYPE, OUTING_TYPE):
        geometry_special_attributes = ['has_geom_detail']
        geometry_dict = obj_dict['geometry']
        geometry = obj.geometry
        for attr in geometry_special_attributes:
            if hasattr(geometry, attr):
                geometry_dict[attr] = getattr(geometry, attr)
    return obj_dict


def serialize(data):
    """Turn dictified data into JSON-ready values (ISO dates, GeoJSON...)."""
    if isinstance(data, str):
        return str(data)
    if isinstance(data, collections.abc.Mapping):
        return dict(list(map(serialize, iter(data.items()))))
    if isinstance(data, collections.abc.Iterable):
        return type(data)(list(map(serialize, data)))
    if isinstance(data, (datetime.date, datetime.datetime)):
        return data.isoformat()
    if isinstance(data, WKBElement):
        return geojson_from_wkbelement(data)
    if isinstance(data, float) and not math.isfinite(data):
        # NaN/Infinity are not valid JSON
        return None

    return data


def set_best_locale(documents, preferred_lang, expunge=True):
    """Set the "best" locale on the given documents.

    The "best" locale is the locale in the given "preferred language" if available.
    Otherwise it is the "most relevant" translation according to `langs_priority`.
    """
    if preferred_lang is None:
        return

    for document in documents:
        # need to detach the document from the session, so that the
        # following change to `document.locales` is not persisted
        if expunge and not inspect(document).detached:
            DBSession.expunge(document)

        if document.locales:
            available_locales = {locale.lang: locale for locale in document.locales}
            best_locale = get_best_locale(available_locales, preferred_lang)
            if best_locale:
                document.locales = [best_locale]


def get_best_locale(available_locales, preferred_lang):
    if preferred_lang in available_locales:
        best_locale = available_locales[preferred_lang]
    else:
        best_locale = next(
            (
                available_locales[lang]
                for lang in langs_priority
                if lang in available_locales
            ),
            None,
        )
    return best_locale


def set_creator(documents, field_name):
    """Set the creator on a list of documents.

    Set the creator (the user who created the first version of a document)
    on a list of documents.
    """
    if not documents:
        return
    document_ids = [o.document_id for o in documents]

    author_for_documents = get_creators(document_ids)

    for document in documents:
        setattr(document, field_name, author_for_documents.get(document.document_id))


def set_author(outings, lang):
    """Set the author (the user who created an outing) on a list of outings."""
    set_creator(outings, 'author')


def set_default_geom_from_associations(doc, linked_docs, update_always=False):
    if update_always or doc.geometry is None or doc.geometry.geom is None:
        default_geom = _get_default_geom(linked_docs)

        if default_geom is not None:
            if doc.geometry is not None:
                doc.geometry.geom = default_geom
            else:
                doc.geometry = DocumentGeometry(geom=default_geom)
        else:
            log.warning(
                f'Creating or updating document {doc.document_id} '
                'without default geometry'
            )


def _get_default_geom(linked_docs):
    if not linked_docs:
        return None

    linked_waypoint_ids = [d['document_id'] for d in linked_docs]
    # Fetch the geometry as EWKB, which carries its SRID, so that it is
    # written back with SRID 3857 whatever the PostGIS / geoalchemy2
    # versions (a plain geometry result may come back without it).
    default_geom = (
        DBSession.query(
            func.ST_AsEWKB(
                func.ST_SetSRID(
                    func.ST_Centroid(
                        func.ST_ConvexHull(func.ST_Collect(DocumentGeometry.geom))
                    ),
                    3857,
                )
            )
        )
        .filter(DocumentGeometry.document_id.in_(linked_waypoint_ids))
        .scalar()
    )

    if default_geom is None:
        return None
    return WKBElement(bytes(default_geom), srid=3857, extended=True)


def etag_cache(request, key):
    """Use the HTTP Entity Tag cache for browser-side caching.

    Use the HTTP Entity Tag cache for Browser side caching
    If a "If-None-Match" header is found, and equivalent to ``key``,
    then a ``304`` HTTP message will be returned with the ETag to tell
    the browser that it should use its current cache of the page.
    Otherwise, the ETag header will be added to the response headers.
    Suggested use is within a view like so:
    .. code-block:: python
        def view(request):
            etag_cache(request, key=1)
            return render('/splash.mako')
    .. note::
        This works because etag_cache will raise an HTTPNotModified
        exception if the ETag received matches the key provided.

    Implementation adapted from:
    https://github.com/Pylons/pylons/blob/799c310/pylons/controllers/util.py#L148
    """
    # we are always using a weak ETag validator
    etag = f'W/"{key}"'
    etag_matcher = request.if_none_match

    if str(key) in etag_matcher:
        headers = [('ETag', etag)]
        if request.response.headers.get('Cache-Control'):
            headers.append(
                ('Cache-Control', request.response.headers.get('Cache-Control'))
            )
        log.debug('ETag match, returning 304 HTTP Not Modified Response')
        raise HTTPNotModified(headers=headers)
    else:
        request.response.headers['ETag'] = etag
        log.debug("ETag didn't match, returning response object")


def set_private_cache_header(request):
    request.response.headers['Cache-Control'] = 'private'


def add_vary(request, header):
    """Add a header to the `Vary` of the answer, keeping the ones already in."""
    current = request.response.headers.get('Vary')
    values = [v.strip() for v in current.split(',') if v.strip()] if current else []
    if header.lower() not in (v.lower() for v in values):
        values.append(header)
    request.response.headers['Vary'] = ', '.join(values)
