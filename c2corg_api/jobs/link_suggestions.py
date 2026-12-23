import logging
import multiprocessing
import os
import threading
import warnings

from sqlalchemy import text
from sqlalchemy.orm import Session

from c2corg_api.linksuggest import load, runs
from c2corg_api.models import DBSession

log = logging.getLogger(__name__)

# a key of pg_try_advisory_lock: one run at a time, whatever the processes
_LOCK_KEY = 0x6C6E6B73  # "lnks"

# the niceness of the thread of a run: the scheduler's other jobs (and the
# requests of its process) first
NICE = 10

# the names, kept in memory by the scheduler's process between the runs
_STATE = runs.State()


def link_suggestions_enabled(settings):
    """Tell whether the scheduler suggests links (`link_suggestions.enabled`)."""
    value = str(settings.get('link_suggestions.enabled', 'false')).strip().lower()
    return value in ('true', '1', 'yes', 'on')


def suggest_links(settings=None):
    """Update the suggestions of internal links: the full run when due, else edits."""
    bind = DBSession.get_bind()
    # the lock belongs to a connection of its own, in autocommit (see linkcheck)
    with bind.connect().execution_options(isolation_level='AUTOCOMMIT') as lock:
        if not lock.execute(
            text('select pg_try_advisory_lock(:key)'), {'key': _LOCK_KEY}
        ).scalar():
            log.info('Link suggestions: another run is going on')
            return None
        try:
            with Session(bind, expire_on_commit=False) as session:
                return _low_priority(
                    runs.run, session, _STATE, None, _full_run_in_child
                )
        finally:
            lock.execute(text('select pg_advisory_unlock(:key)'), {'key': _LOCK_KEY})


def _low_priority(function, *args):
    """Call a function in a thread of its own, niced (`NICE`); return its result.

    Linux sets the niceness per thread: the scheduler's pool thread would keep
    it (an unprivileged process cannot lower it back). The niceness weighs only
    against the threads of the same container (cgroup): against the other
    containers of the host, see the CPU shares of the container.
    """
    result, error = [], []

    def target():
        try:
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), NICE)
        except AttributeError, OSError:
            log.warning('Link suggestions: the run could not be niced')
        try:
            result.append(function(*args))
        except BaseException as e:
            error.append(e)

    thread = threading.Thread(target=target, name='link-suggestions')
    thread.start()
    thread.join()
    if error:
        raise error[0]
    return result[0]


def _full_run_in_child(session, state, now):
    """Do the full run in a child process; return its counts.

    The memory of a run stays with the process that did it: a few objects still
    alive (cache entries, names) among those of the run keep their pages, which
    neither `gc.collect()` nor glibc's `malloc_trim` give back (2026-12-23: the
    scheduler went from 200 to 340 MB and stayed so). A child gives everything
    back when it ends. Forked, not spawned: it shares the imports of the
    scheduler (165 MB) instead of loading them again, which the workers VM
    (1 GB) has no room for. It inherits the niceness of the thread that forks
    it (`_low_priority`). It sends back its names (about 20 MB): those of the
    signatures it stored, which the next runs compare with.
    """
    bind = session.get_bind()
    context = multiprocessing.get_context('fork')
    receiver, sender = context.Pipe(duplex=False)

    def child():
        receiver.close()
        # The connections of the parent stay its own: a new pool for the child
        # (SQLAlchemy, "Using Connection Pools with Multiprocessing or
        # os.fork()"). The old one stays referenced, and the child ends with
        # os._exit: none of its connections is closed, which would end the
        # parent's (they share the sockets).
        parent_pool = bind.pool  # noqa: F841
        bind.dispose(close=False)
        try:
            child_state = runs.State()
            with Session(bind, expire_on_commit=False) as own:
                counts = runs.full_run(own, child_state, now)
            result = (None, counts, child_state.names)
        except BaseException as e:
            result = (repr(e)[:2000], None, None)
        sender.send(result)
        sender.close()
        # at once: no finalizer, no garbage collection (the old pool) after it
        os._exit(0)

    # the child loads its own names, and sends them back
    state.names = None
    load.release_memory()
    process = context.Process(target=child, name='link-suggestions-full-run')
    with warnings.catch_warnings():
        # "use of fork() may lead to deadlocks in the child": the child takes
        # no lock of the other threads, it only uses connections of its own
        warnings.filterwarnings(
            'ignore', 'This process .* is multi-threaded', DeprecationWarning
        )
        process.start()
    sender.close()
    try:
        error, counts, names = receiver.recv()
    except EOFError, OSError:  # killed before sending, or while
        error, counts, names = None, None, None
    finally:
        receiver.close()
        # waited for whatever happens: its CPU counted (`runs.run`), no zombie
        process.join()
    if counts is None:
        error = error or f'its process ended with code {process.exitcode}'
        raise RuntimeError(f'Link suggestions: the full run failed: {error}')
    state.names = names
    state.since = now
    return counts
