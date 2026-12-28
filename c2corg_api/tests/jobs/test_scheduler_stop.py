import threading
import time

from apscheduler.schedulers.background import BackgroundScheduler

from c2corg_api.jobs import stop_scheduler


def test_stop_waits_for_the_job_in_progress():
    started, release, ended = threading.Event(), threading.Event(), threading.Event()

    def job():
        started.set()
        release.wait(5)  # runs until the test lets it end
        ended.set()

    scheduler = BackgroundScheduler()
    scheduler.start()
    try:
        scheduler.add_job(job, trigger='date')
        assert started.wait(5)
        # The scheduler thread removes the one-off job from its store just after
        # starting it; a shutdown before that empties the store first, and the
        # removal then fails in that thread (JobLookupError): wait for it.
        deadline = time.monotonic() + 5
        while scheduler.get_jobs() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not scheduler.get_jobs()

        stopper = threading.Thread(target=stop_scheduler, args=(scheduler,))
        stopper.start()
        stopper.join(0.2)
        # the job cannot end before `release`: the stop must still be waiting
        assert stopper.is_alive()
        assert not ended.is_set()
    finally:
        release.set()

    stopper.join(5)
    assert not stopper.is_alive()
    assert ended.is_set()
    assert not scheduler.running


def test_stop_twice_is_harmless():
    scheduler = BackgroundScheduler()
    scheduler.start()
    stop_scheduler(scheduler)
    stop_scheduler(scheduler)
    assert not scheduler.running
