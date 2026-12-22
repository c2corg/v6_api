import threading
import time

from apscheduler.schedulers.background import BackgroundScheduler

from c2corg_api.jobs import stop_scheduler


def test_stop_waits_for_the_job_in_progress():
    started, ended = threading.Event(), threading.Event()

    def job():
        started.set()
        time.sleep(0.5)
        ended.set()

    scheduler = BackgroundScheduler()
    scheduler.start()
    scheduler.add_job(job, trigger='date')
    assert started.wait(5)
    # The scheduler thread removes the one-off job from its store just after
    # starting it; a shutdown before that empties the store first, and the
    # removal then fails in that thread (JobLookupError): wait for it.
    deadline = time.monotonic() + 5
    while scheduler.get_jobs() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not scheduler.get_jobs()
    assert not ended.is_set()

    stop_scheduler(scheduler)

    assert ended.is_set()
    assert not scheduler.running


def test_stop_twice_is_harmless():
    scheduler = BackgroundScheduler()
    scheduler.start()
    stop_scheduler(scheduler)
    stop_scheduler(scheduler)
    assert not scheduler.running
