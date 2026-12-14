"""Run the markdown parsing in child processes, with a time limit.

Python-Markdown has inputs whose parsing time grows with the square of their
length (a 400 KB text can take minutes), and a thread cannot be stopped. A
child process can: a parsing that takes too long is killed, and the child is
replaced. The parsing of the API also runs in parallel this way, instead of
one at a time under the lock of the parser.
"""

import logging
import multiprocessing
import queue

log = logging.getLogger(__name__)


# the longest a child takes to start (the first one starts the forkserver,
# which imports the parser: about a second)
START_TIMEOUT = 30


class ParseTimeoutError(Exception):
    """The parsing took longer than the time limit: its child was killed."""


def _serve(conn):
    """Run the calls sent by the parent until it closes the pipe."""
    # ready: the time limit of the calls does not count the start
    conn.send(None)
    while True:
        try:
            func, args = conn.recv()
        except EOFError:
            return
        try:
            result = (True, func(*args))
        except Exception as e:  # sent back, raised again in the parent
            result = (False, e)
        conn.send(result)


class _Child:
    """One child process and the pipe to it."""

    def __init__(self, context):
        self.conn, child_conn = context.Pipe()
        self.process = context.Process(target=_serve, args=(child_conn,), daemon=True)
        self.process.start()
        child_conn.close()
        if not self.conn.poll(START_TIMEOUT):
            self.stop()
            raise OSError('the markdown child process did not start')
        self.conn.recv()

    def call(self, func, args, timeout):
        self.conn.send((func, args))
        if not self.conn.poll(timeout):
            raise ParseTimeoutError
        return self.conn.recv()

    def stop(self):
        self.process.kill()
        self.process.join()
        self.conn.close()


class ParserPool:
    """A fixed number of children, each one running one call at a time."""

    def __init__(self, size, timeout, preload=()):
        self.timeout = timeout
        # forkserver: the children start from a clean process that imported
        # the parser already (not a fork of the threads of the API)
        self._context = multiprocessing.get_context('forkserver')
        self._context.set_forkserver_preload(list(preload))
        # the children are started at their first call
        self._idle = queue.LifoQueue()
        for _ in range(size):
            self._idle.put(None)

    def run(self, func, *args):
        """Return func(*args), run in a child; raise ParseTimeoutError."""
        child = self._idle.get()
        try:
            if child is None or not child.process.is_alive():
                child = _Child(self._context)
            ok, value = child.call(func, args, self.timeout)
        except ParseTimeoutError:
            child.stop()
            child = None
            raise
        except EOFError, OSError:
            # the child died (killed by the system...): the next call starts
            # another one
            log.exception('A markdown child process died')
            if child is not None:
                child.stop()
            child = None
            raise
        finally:
            self._idle.put(child)
        if not ok:
            raise value
        return value
