"""The answer of the simple search (web.search)."""

from pydantic import ConfigDict

from c2corg_api.web.responses import ResponseModel
from c2corg_api.web.responses.documents import Documents


class SearchResults(ResponseModel):
    model_config = ConfigDict(
        json_schema_extra={
            'description': (
                'The documents matching the word, by document type, as the '
                'listings answer them: only the types searched (`t`), and the '
                'profiles (`users`) for an authenticated user only. A number is '
                'searched as a document id, in every type. `total` counts all '
                'the matches, `documents` holds at most `limit` of them.'
            ),
        }
    )

    waypoints: Documents = None
    xreports: Documents = None
    routes: Documents = None
    outings: Documents = None
    areas: Documents = None
    articles: Documents = None
    books: Documents = None
    maps: Documents = None
    images: Documents = None
    users: Documents = None
