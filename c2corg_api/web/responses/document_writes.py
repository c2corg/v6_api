"""The answers of the document writes and of the forum topics."""
# As the views build them: views.document (create_document, put_document,
# which the creations and updates of every type call), views.image (the list
# of images), views.forum (create_topic, which passes Discourse's answer
# through). The updates answer the shared `Empty`.

from pydantic import ConfigDict, Field

from c2corg_api.web.responses import ResponseModel


class DocumentCreated(ResponseModel):
    """The id of the created document."""

    document_id: int


class ImagesCreated(ResponseModel):
    """The ids of the created images."""

    images: list[DocumentCreated] = Field(
        description='One per image of the list, in its order.'
    )


class ForumTopic(ResponseModel):
    model_config = ConfigDict(
        extra='allow',
        json_schema_extra={
            'description': (
                'The first post of the topic, as Discourse answers it: see '
                '[its documentation]'
                '(https://docs.discourse.org/#tag/Posts/operation/createTopicPostPM).'
            ),
        },
    )

    topic_id: int = Field(
        None,
        description='The topic, now the comments of the document; left out if '
        'Discourse did not create one.',
    )
