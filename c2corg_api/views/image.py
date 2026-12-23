import functools
import os
import re

import requests
from sqlalchemy import and_, exists

from c2corg_api.httpexceptions import (
    HTTPBadRequest,
    HTTPForbidden,
    HTTPFound,
    HTTPInternalServerError,
    HTTPNotFound,
)
from c2corg_api.models import DBSession
from c2corg_api.models.association import Association
from c2corg_api.models.common.fields_image import fields_image
from c2corg_api.models.document import ArchiveDocumentLocale
from c2corg_api.models.document_history import has_been_created_by
from c2corg_api.models.feed import update_feed_images_upload
from c2corg_api.models.image import (
    IMAGE_TYPE,
    ArchiveImage,
    Image,
    get_image_filenames,
)
from c2corg_api.models.user_profile import USERPROFILE_TYPE
from c2corg_api.schemas.base import body_validator
from c2corg_api.schemas.image import (
    ImageCreateSchema,
    ImageListCreateSchema,
    ImageUpdateSchema,
    image_schema,
)
from c2corg_api.search.notify_sync import run_on_successful_transaction
from c2corg_api.views import set_creator as set_creator_on_documents
from c2corg_api.views.document import (
    collection_get,
    insert_document,
    make_validator_create,
    make_validator_update,
    put_document,
    read_document,
    validate_document,
)
from c2corg_api.views.document_info import document_info
from c2corg_api.views.document_preview import document_preview
from c2corg_api.views.document_schemas import image_documents_config
from c2corg_api.views.document_version import document_version
from c2corg_api.views.resource import write
from c2corg_api.views.validation import (
    validate_associations,
    validate_associations_in,
    validate_id,
)
from c2corg_api.web.responses.document_writes import ImagesCreated

# Let browsers cache the redirect to the media server: the image filename
# for a given document id is stable, so the target rarely changes.
PROXY_CACHE_CONTROL = 'public, max-age=86400'


# A thumbnail key of the image service: <seconds>_<random><suffix>.<ext>, the
# suffixes in capitals (BI, MI, SI). Deleting an image deletes its file and
# the thumbnails named after it: a thumbnail of another image taken as the
# file of an image would be deleted with it.
THUMBNAIL_KEY = re.compile(r'^\d+_\d+[A-Z]+\.')


def is_thumbnail_key(filename):
    """Tell if a filename is the key of a thumbnail on the image service."""
    return THUMBNAIL_KEY.match(filename) is not None


def check_filename_unique(image, request):
    """Check that the filename of a new image is used by no other image."""
    # The image service names a file at its upload, and the client sends the
    # name. Another image's file, current or kept by an older version (e.g.
    # before a rotation), would be deleted with the new image.
    if 'filename' not in image:
        return
    filename = image['filename']
    if is_thumbnail_key(filename):
        request.errors.add('body', 'filename', 'Invalid filename')
        return
    used = (
        DBSession.query(Image.document_id).filter(Image.filename == filename).first()
        or DBSession.query(ArchiveImage.id)
        .filter(ArchiveImage.filename == filename)
        .first()
    )
    if used is not None:
        request.errors.add('body', 'filename', 'Unique')


def validate_filename_update(request, **kwargs):
    """Check that a new filename of an image is used by no other image."""
    # "Upload a new version" of the edit form sends the file the image service
    # just named. An older file of the same image (e.g. before a rotation) is
    # allowed, another image's file would be deleted with this one.
    document = request.validated.get('document') or {}
    if 'filename' not in document or 'document_id' not in document:
        return
    document_id = document['document_id']
    filename = document['filename']
    image = DBSession.get(Image, document_id)
    if image is None or image.filename == filename:
        return
    if is_thumbnail_key(filename):
        request.errors.add('body', 'document.filename', 'Invalid filename')
        return
    used = (
        DBSession.query(Image.document_id)
        .filter(Image.filename == filename, Image.document_id != document_id)
        .first()
        or DBSession.query(ArchiveImage.id)
        .filter(
            ArchiveImage.filename == filename,
            ArchiveImage.document_id != document_id,
        )
        .first()
    )
    if used is not None:
        request.errors.add('body', 'document.filename', 'Unique')


base_validate_image_create = make_validator_create(fields_image.get('required'))
base_validate_image_update = make_validator_update(fields_image.get('required'))


def validate_image_create(request, **kwargs):
    base_validate_image_create(request, **kwargs)
    check_filename_unique(request.validated, request)


def validate_image_update(request, **kwargs):
    base_validate_image_update(request, **kwargs)
    validate_filename_update(request, **kwargs)


validate_associations_create = functools.partial(
    validate_associations, IMAGE_TYPE, True
)
validate_associations_update = functools.partial(
    validate_associations, IMAGE_TYPE, False
)


def validate_list_image_create(request, **kwargs):
    if not request.validated.get('images'):
        return

    for image in request.validated['images']:
        validate_document(image, request, fields_image.get('required'), updating=False)
        check_filename_unique(image, request)


def validate_list_associations_create(request, **kwargs):
    if not request.validated.get('images'):
        return

    for document in request.validated['images']:
        associations_in = document.get('associations', None)
        if not associations_in:
            continue
        document['associations'] = validate_associations_in(
            associations_in, IMAGE_TYPE, request.errors
        )


def insert_image(request, document_in):
    """Insert an image document, and publish its file on the image backend."""
    document = insert_document(request, document_in, image_schema)
    publish_image_in_backend(request, document.filename)

    return document


def before_image_update(request, document, document_in):
    """Publish the new file of an image on the image backend."""
    if document.filename != document_in.filename:
        publish_image_in_backend(request, document_in.filename)


def image_backend_endpoint(settings, action):
    """Build the URL of an image backend endpoint.

    A trailing slash in `image_backend.url` must not produce a `//` path,
    which the image backend answers with a 404.
    """
    return '{}/{}'.format(settings['image_backend.url'].rstrip('/'), action)


def publish_image_in_backend(request, filename):
    settings = request.registry.settings
    url = image_backend_endpoint(settings, 'publish')
    data = {'secret': settings['image_backend.secret_key'], 'filename': filename}

    response = requests.post(url, data, timeout=int(settings['url.timeout']))

    if response.status_code != 200:
        raise HTTPInternalServerError(
            f'Image backend returns : {response.status_code} {response.reason}'
        )


def delete_all_files_for_image(document_id, request):
    """Delete the files of an image document after commit.

    When the current database transaction is committed successfully,
    delete all files of the given image document by making a request to
    the image service.
    Note that no error is raised if this requests fails.
    """
    filenames_result = (
        DBSession.query(ArchiveImage.filename)
        .filter(ArchiveImage.document_id == document_id)
        .group_by(ArchiveImage.filename)
        .all()
    )
    filenames = [f for (f,) in filenames_result]
    # the files another image uses too, current or in an older version, stay
    shared = {
        f
        for (f,) in DBSession.query(Image.filename).filter(
            Image.filename.in_(filenames), Image.document_id != document_id
        )
    } | {
        f
        for (f,) in DBSession.query(ArchiveImage.filename).filter(
            ArchiveImage.filename.in_(filenames),
            ArchiveImage.document_id != document_id,
        )
    }
    filenames = [f for f in filenames if f not in shared]
    if not filenames:
        return

    settings = request.registry.settings
    url = image_backend_endpoint(settings, 'delete')

    def send_delete_request():
        response = requests.post(
            url,
            data={
                'secret': settings['image_backend.secret_key'],
                'filenames': filenames,
            },
            timeout=int(settings['url.timeout']),
        )

        if response.status_code != 200:
            raise HTTPInternalServerError(
                f'Deleting image files failed: {response.status_code} {response.reason}'
            )

    run_on_successful_transaction(send_delete_request)


def restore_files_of_images(filenames, request):
    """Restore deleted image files; return those that could not be."""
    # The image service brings back the files and their thumbnails from the
    # versions the bucket keeps (30 days). Called before the commit: a failure
    # cancels the restoring of the document.
    settings = request.registry.settings
    response = requests.post(
        image_backend_endpoint(settings, 'restore'),
        data={'secret': settings['image_backend.secret_key'], 'filenames': filenames},
        timeout=int(settings['url.timeout']),
    )
    if response.status_code != 200:
        raise HTTPInternalServerError(
            f'Restoring image files failed: {response.status_code} {response.reason}'
        )
    return response.json().get('missing', [])


@write(
    validators=[
        body_validator(ImageCreateSchema),
        validate_image_create,
        validate_associations_create,
    ],
    permission='authenticated',
    json=True,
)
def create_image(request):
    document_in = request.validated
    document = insert_image(request, document_in)
    return {'document_id': document.document_id}


@write(
    validators=[
        body_validator(ImageUpdateSchema),
        validate_id,
        validate_image_update,
        validate_associations_update,
    ],
    permission='authenticated',
    json=True,
)
def update_image(request):
    if not request.has_permission('moderator'):
        image_id = request.validated['id']
        image = DBSession.get(Image, image_id)
        if image is None:
            raise HTTPNotFound(f'No image found for id {image_id}')
        new_image_type = request.validated['document']['image_type']
        if new_image_type == 'copyright':
            if new_image_type != image.image_type:
                raise HTTPForbidden('No permission to change to copyright type')
        elif image.image_type == 'collaborative':
            if new_image_type != image.image_type:
                raise HTTPBadRequest(
                    'Image type cannot be changed for collaborative images'
                )
        # personal images should only be modifiable by
        # their creator and moderators
        elif not has_been_created_by(image_id, request.authenticated_userid):
            raise HTTPForbidden('No permission to change this image')
    return put_document(
        request,
        Image,
        image_schema,
        before_update=functools.partial(before_image_update, request),
    )


# only `collection_post`: it posts a list of images


# `home=true`: the images of the gallery of the home page, without the images
# of the user profiles (with a search, `home` is not a search parameter: it
# changes nothing)
HOME_PARAM = 'home'


def list_images(request):
    listing_filter = None
    if request.GET.get(HOME_PARAM) in ('true', 'True', '1'):
        listing_filter = ('home', _not_of_a_profile())
    return collection_get(
        request, IMAGE_TYPE, image_documents_config, listing_filter=listing_filter
    )


def _not_of_a_profile():
    """Return the condition of the images not associated to a user profile."""
    return ~exists().where(
        and_(
            Association.child_document_id == Image.document_id,
            Association.parent_document_type == USERPROFILE_TYPE,
        )
    )


def get_image(request):
    return read_document(
        request, image_documents_config, image_schema, set_custom_fields=set_creator
    )


@write(
    validators=[
        body_validator(ImageListCreateSchema),
        validate_list_image_create,
        validate_list_associations_create,
    ],
    permission='authenticated',
    json=True,
)
def create_images(request):
    images_in = request.validated['images']

    image_ids = []
    images = []
    for document_in in images_in:
        document = insert_image(request, document_in)
        images.append(document)
        image_ids.append({'document_id': document.document_id})

    update_feed_images_upload(images, images_in, request.authenticated_userid)

    return {'images': image_ids}


def get_image_info(request):
    return document_info(request, image_documents_config)


def get_image_preview(request):
    return document_preview(request, image_documents_config)


def validate_size(request, **kwargs):
    """Check if size is one of the available sizes."""
    size = request.GET.get('size', None)
    if size in (None, 'SI', 'MI', 'BI'):
        request.validated['size'] = size
    else:
        request.errors.add('querystring', 'size', 'invalid size')


def validate_extension(request, **kwargs):
    """Check if the extension is an modern one."""
    ext = request.GET.get('extension', None)
    size = request.GET.get('size', None)
    if (ext is None) or (ext in ('webp', 'avif') and size is not None):
        request.validated['extension'] = ext
    else:
        request.errors.add('querystring', 'extension', 'invalid extension')


def redirect_to_image(request):
    document_id = request.validated['id']
    size = request.validated['size']
    extension = request.validated['extension']
    # follows merged images to their target, whose files still exist
    filename = get_image_filenames([document_id]).get(document_id)
    if filename is None:
        raise HTTPNotFound()
    image_url = request.registry.settings['image_url']
    if size is None:
        location = f'{image_url}{filename}'
    else:
        base, ext = os.path.splitext(filename)
        if extension is None:
            # the base thumbnails of an SVG or of an AVIF original are JPEG
            ext = '.jpg' if ext in ('.svg', '.avif') else ext
        else:
            ext = '.' + extension
        location = f'{image_url}{base}{size}{ext}'
    return HTTPFound(location, headers={'Cache-Control': PROXY_CACHE_CONTROL})


def set_creator(image):
    """Set the creator (the user who created an image) on an image."""
    set_creator_on_documents([image], 'creator')


def get_image_version(request):
    return document_version(
        request, ArchiveImage, IMAGE_TYPE, ArchiveDocumentLocale, image_schema
    )


# its answer, for the OpenAPI document (web.openapi.document_responses)
create_images.response_schema = ImagesCreated
