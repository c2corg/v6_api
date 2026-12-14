import time

import pytest

import c2corg_api.markdown as c2c_markdown
from c2corg_api.markdown import get_text_references, parse_code
from c2corg_api.markdown.img import make_image_size_resolver, make_image_url_resolver
from c2corg_api.markdown.pool import ParserPool, ParseTimeoutError

# parsed in more than a second (python-markdown 3.11.3: unclosed brackets)
SLOW_TEXT = '[' * 20_000


@pytest.fixture(scope='module')
def pool():
    pool = ParserPool(1, 2, preload=['c2corg_api.markdown'])
    # the first call starts the child
    pool.run(sum, [0])
    return pool


@pytest.fixture
def quick_pool(monkeypatch):
    # parse_code() and get_text_references() in a child, killed after 0.5 s
    pool = ParserPool(1, 0.5, preload=['c2corg_api.markdown'])
    pool.run(sum, [0])
    monkeypatch.setattr(c2c_markdown, '_parser_pool', pool)
    return pool


def test_run(pool):
    assert pool.run(sum, [1, 2]) == 3


def test_error_raised_again(pool):
    with pytest.raises(ValueError):
        pool.run(int, 'x')
    # the child goes on
    assert pool.run(sum, [1]) == 1


def test_timeout_kills_the_child():
    pool = ParserPool(1, 0.2, preload=['c2corg_api.markdown'])
    pool.run(sum, [0])

    start = time.monotonic()
    with pytest.raises(ParseTimeoutError):
        pool.run(time.sleep, 10)
    assert time.monotonic() - start < 2

    # another child answers the next calls
    assert pool.run(sum, [2]) == 2


def test_parse_code_too_long(quick_pool):
    start = time.monotonic()
    assert parse_code(SLOW_TEXT) == c2c_markdown._PARSER_EXCEPTION_MESSAGE
    assert time.monotonic() - start < 3
    assert parse_code('**a**') == '<p><strong>a</strong></p>'


def test_text_references_too_long(quick_pool):
    assert get_text_references(SLOW_TEXT) == ([], [], {})


def test_child_parses_as_this_process(quick_pool, monkeypatch):
    # the resolvers go to the child (picklable), the HTML is the same
    text = '[img=1/] [[waypoints/3|a]] [b](https://example.org)\n\n# c #d'
    args = (
        make_image_url_resolver('https://media.example.org/', {1: 'one.jpg'}),
        make_image_size_resolver({1: (4000, 3000)}),
        {3: 'waypoints'}.get,
        {'https://example.org'},
    )
    in_child = parse_code(text, *args)

    monkeypatch.setattr(c2c_markdown, '_parser_pool', None)
    assert in_child == parse_code(text, *args)
    assert 'c2c:url="https://media.example.org/oneMI.jpg"' in in_child


def test_many_headers_with_the_same_title(monkeypatch):
    # their ids are found at once, not by trying _1, _2... for each one.
    # Parsed in this process: on a slow CI machine, the time limit of the
    # children would cut it
    monkeypatch.setattr(c2c_markdown, '_parser_pool', None)
    count = 3000
    start = time.monotonic()
    html = parse_code('# a\n' * count)
    assert time.monotonic() - start < 2
    assert f'id="a_{count - 1}"' in html
