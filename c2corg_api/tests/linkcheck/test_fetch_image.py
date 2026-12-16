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


def test_compressed_length_is_not_compared():
    # gzip: the length sent counts the compressed bytes, the body is decoded
    response = _Response(
        [b'x' * 900], {'Content-Length': '38', 'Content-Encoding': 'gzip'}
    )
    assert _read(response) == b'x' * 900
