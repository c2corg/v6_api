import socket
import threading
import time

import pytest

from c2corg_api.linkcheck import fetch as f

HEAD_200 = (
    b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 1000000\r\n\r\n'
)
HEAD_302 = (
    b'HTTP/1.1 302 Found\r\nLocation: ftp://example.com/\r\n'
    b'Content-Length: 1000000\r\n\r\n'
)


@pytest.fixture
def slow_server(monkeypatch):
    """Start a local server that sends a start, then one more piece every 0.1 s."""
    listener = socket.create_server(('127.0.0.1', 0))
    port = listener.getsockname()[1]
    stop = threading.Event()

    def serve(start, piece):
        listener.settimeout(5)
        conn, _ = listener.accept()
        with conn:
            conn.recv(4096)
            try:
                conn.sendall(start)
                while not stop.wait(0.1):
                    conn.sendall(piece)
            except OSError:
                pass

    def start(start, piece):
        threading.Thread(target=serve, args=(start, piece), daemon=True).start()
        return f'http://example.com:{port}/'

    # the server is local: the address check is not what is tested here
    monkeypatch.setattr(f, 'resolve_public', lambda host, port: '127.0.0.1')
    monkeypatch.setitem(f.PORTS, 'http', port)
    monkeypatch.setattr(f, 'TOTAL_TIMEOUT', 1)
    yield start
    stop.set()
    listener.close()


@pytest.mark.parametrize(
    ('start', 'piece', 'error'),
    [
        # headers without end: stopped at the deadline
        (b'HTTP/1.1 200 OK\r\n', b'X-A: b\r\n', f.TIMEOUT),
        # a redirection with a long body: not read, the next URL is refused
        (HEAD_302, b'a', f.SCHEME),
    ],
)
def test_slow_answer_stopped_at_the_deadline(slow_server, start, piece, error):
    """Test that a server sending a little now and then times out at the deadline."""
    url = slow_server(start, piece)
    begin = time.monotonic()
    answer = f.fetch(url)
    assert time.monotonic() - begin < 3
    assert answer.error == error


def test_slow_body_stopped_at_the_deadline(slow_server):
    """Test that a page sent slowly gives what came before the deadline."""
    url = slow_server(HEAD_200 + b'<title>Slow</title>', b'a')
    begin = time.monotonic()
    answer = f.fetch(url)
    assert time.monotonic() - begin < 3
    assert answer.http_status == 200
    assert answer.title == 'Slow'


def test_slow_lookup_stopped_at_the_deadline(monkeypatch):
    """Test that a lookup of the name longer than the deadline times out."""
    done = threading.Event()

    def slow_lookup(host, port):
        done.wait(2)
        return '127.0.0.1'

    monkeypatch.setattr(f, 'resolve_public', slow_lookup)
    begin = time.monotonic()
    answer = f.fetch('http://example.com/', timeout=0.3)
    assert time.monotonic() - begin < 1
    assert answer.error == f.TIMEOUT
    done.set()


def test_no_connection_after_the_deadline(monkeypatch):
    """Test that a lookup ending after the deadline leaves no time to connect."""
    connected = []
    monkeypatch.setattr(f, 'resolve_public', lambda host, port: '127.0.0.1')
    monkeypatch.setattr(
        f.urllib3, 'HTTPConnectionPool', lambda *a, **k: connected.append(a)
    )
    answer = f.fetch('http://example.com/', timeout=-1)
    assert answer.error == f.TIMEOUT
    assert connected == []


def test_watchdog_stopped_after_the_fetch():
    """Test that a fetch done before its deadline leaves no timer running."""
    watchdog = f._Watchdog(time.monotonic() + 60)
    watchdog.stop()
    assert not watchdog.fired
    assert not watchdog._timer.is_alive()
