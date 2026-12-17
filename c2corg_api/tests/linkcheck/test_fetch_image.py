"""The body of an image, read whole or not at all (fetch(..., image=True))."""

import time

import pytest
from urllib3.exceptions import ReadTimeoutError

from c2corg_api.linkcheck import fetch as f


class _Response:
    def __init__(self, chunks, headers=None, fail=False):
        self._chunks = list(chunks)
        self.headers = headers or {}
        self._fail = fail

    def read1(self, size):
        if self._chunks:
            return self._chunks.pop(0)
        if self._fail:
            raise ReadTimeoutError(None, None, 'cut')
        return b''

    def release_conn(self):
        pass


class _Watchdog:
    def __init__(self, fired=False):
        self.fired = fired


def _read(response, fired=False, limit=f.MAX_BYTES):
    return f._read_whole(response, time.monotonic() + 5, _Watchdog(fired), limit)


def test_whole():
    assert _read(_Response([b'ab', b'cd'], {'Content-Length': '4'})) == b'abcd'
    # no length sent: whole once the end is read
    assert _read(_Response([b'ab', b'cd'])) == b'abcd'


@pytest.mark.parametrize(
    ('response', 'fired'),
    [
        # the connection cut before the end, no length sent
        (_Response([b'ab'], fail=True), False),
        # the watchdog cut it (the deadline)
        (_Response([b'ab']), True),
        # shorter than the length sent
        (_Response([b'ab'], {'Content-Length': '4'}), False),
        # nothing
        (_Response([]), False),
    ],
)
def test_cut_is_nothing(response, fired):
    assert _read(response, fired) is None


def test_larger_than_the_limit_is_nothing():
    assert _read(_Response([b'abc', b'def']), limit=4) is None


def test_compressed_is_nothing():
    # asked not compressed: a gzip stream cut short decodes to a part, without
    # an error, so a compressed answer is refused whatever its length
    response = _Response(
        [b'x' * 900], {'Content-Length': '38', 'Content-Encoding': 'gzip'}
    )
    assert _read(response) is None
    assert _read(_Response([b'ab'], {'Content-Encoding': 'identity'})) == b'ab'


def test_redirect_not_allowed_is_not_asked(monkeypatch):
    opened = []

    class _Redirect:
        status = 302
        headers = {'Location': 'https://elsewhere.example/a.jpg'}

        def close(self):
            pass

    def open_(scheme, host, port, path, deadline, watchdog, image=False):
        opened.append((host, image))
        return _Redirect()

    monkeypatch.setattr(f, '_open', open_)
    answer = f.fetch(
        'https://i.ytimg.com/vi/x/hq.jpg',
        image=True,
        allowed=lambda url: url.startswith('https://i.ytimg.com/'),
    )
    assert answer.error == f.NOT_ALLOWED
    assert answer.urls == [
        'https://i.ytimg.com/vi/x/hq.jpg',
        'https://elsewhere.example/a.jpg',
    ]
    assert opened == [('i.ytimg.com', True)]


def test_an_image_is_asked_not_compressed(monkeypatch):
    sent = {}

    class _Pool:
        ConnectionCls = None

        def __init__(self, *args, **kwargs):
            pass

        def urlopen(self, method, path, headers, **kwargs):
            sent.update(headers)
            raise f.urllib3.exceptions.HTTPError('stop')

    monkeypatch.setattr(f, '_resolve_before', lambda host, port, deadline: '192.0.2.1')
    monkeypatch.setattr(f.urllib3, 'HTTPSConnectionPool', _Pool)
    f.fetch('https://i.ytimg.com/vi/x/hq.jpg', image=True)
    assert sent['Accept-Encoding'] == 'identity'
    f.fetch('https://example.com/')
    assert sent['Accept-Encoding'] == 'gzip, deflate'
