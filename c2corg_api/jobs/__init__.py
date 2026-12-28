import atexit
import logging

from apscheduler.events import EVENT_JOB_ERROR
from apscheduler.schedulers.background import BackgroundScheduler

from c2corg_api.harvest.runner import enabled_harvesters, harvest_tick

# the module, not its function of the same name: importing the function here
# would hide the submodule (`c2corg_api.jobs.harvest_partner_outings`)
from c2corg_api.jobs import harvest_partner_outings as partner_outings
from c2corg_api.jobs.harvest import compact_avalanche_bulletins, prune_harvest
from c2corg_api.jobs.link_checker import check_links, link_checker_enabled
from c2corg_api.jobs.link_suggestions import link_suggestions_enabled, suggest_links
from c2corg_api.jobs.participant_notifications import notify_added_participants
from c2corg_api.jobs.process_removals import process_removals, removals_auto
from c2corg_api.jobs.purge_deleted_documents import purge_deleted_documents
from c2corg_api.jobs.purge_expired_tokens import purge_token
from c2corg_api.jobs.purge_non_activated_accounts import purge_account
from c2corg_api.jobs.route_crowding import refresh_route_crowding
from c2corg_api.jobs.video_checker import check_videos, video_checker_enabled
from c2corg_api.jobs.weather_stations import maintain_weather_observations

log = logging.getLogger(__name__)


def exception_listener(event):
    log.exception('The job crashed')


def configure_scheduler_from_config(settings):
    # a job starting late (a busy process or VM) still runs, once, instead of
    # being dropped after the 1 s of grace APScheduler gives by default
    scheduler = BackgroundScheduler(
        job_defaults={'misfire_grace_time': 60, 'coalesce': True}
    )
    scheduler.start()

    # run `purge_account` job at 0:00
    scheduler.add_job(
        purge_account,
        id='purge_account',
        name='Purge accounts which where not activated',
        trigger='cron',
        hour=0,
        minute=0,
    )

    # run `purge_token` job every hour, at :30: it also closes the forum
    # session of the users whose token expired (a token may last a day)
    scheduler.add_job(
        purge_token,
        id='purge_token',
        name='Purge expired tokens',
        trigger='cron',
        minute=30,
        kwargs={'settings': settings},
    )

    # tell the users added to an outing or an xreport (an email, the comments
    # to watch)
    # every 30 seconds: 1 to 1.5 minutes after the association
    # (PARTICIPANT_NOTIFICATION_DELAY)
    scheduler.add_job(
        notify_added_participants,
        id='notify_added_participants',
        name='Tell the users added to an outing or an xreport',
        trigger='interval',
        seconds=30,
        max_instances=1,
        coalesce=True,
        kwargs={'settings': settings},
    )

    # run `purge_deleted_documents` job at 1:00
    scheduler.add_job(
        purge_deleted_documents,
        id='purge_deleted_documents',
        name='Purge the deleted documents kept longer than the retention',
        trigger='cron',
        hour=1,
        minute=0,
    )

    # run `refresh_route_crowding` at 3:30: the box "When to go" of the routes
    # (with the outings of the day before)
    scheduler.add_job(
        refresh_route_crowding,
        id='refresh_route_crowding',
        name='Compute again the crowding of the routes by month',
        trigger='cron',
        hour=3,
        minute=30,
    )

    # run `process_removals` every hour, at :15, once switched on: the first
    # removals are run by hand (scripts/users/process_removals.py)
    if removals_auto(settings):
        scheduler.add_job(
            process_removals,
            id='process_removals',
            name='Remove the accounts of the validated removal requests',
            trigger='cron',
            minute=15,
            kwargs={'settings': settings},
        )

    # harvest the sources (avalanche bulletins, partner outings...) once
    # switched on (harvest.enabled, harvest.<name>.enabled): each source says
    # when it is due; a tick still running makes the next wait
    if enabled_harvesters(settings):
        scheduler.add_job(
            harvest_tick,
            id='harvest_tick',
            name='Harvest the due sources',
            trigger='interval',
            minutes=1,
            max_instances=1,
            coalesce=True,
            kwargs={'settings': settings},
        )
        # run `prune_harvest` at 2:00
        scheduler.add_job(
            prune_harvest,
            id='prune_harvest',
            name='Prune the old harvest payloads and superseded bulletins',
            trigger='cron',
            hour=2,
            minute=0,
        )
        # run `compact_avalanche_bulletins` the 1st of each month at 3:00
        scheduler.add_job(
            compact_avalanche_bulletins,
            id='compact_avalanche_bulletins',
            name='Remove the customData of the bulletins older than 18 months',
            trigger='cron',
            day=1,
            hour=3,
            minute=0,
        )
        # run `maintain_weather_observations` at 2:30: the summaries of the
        # days of the weather stations, then the pruning of their observations
        scheduler.add_job(
            maintain_weather_observations,
            id='maintain_weather_observations',
            name='Summarise the weather days and prune the old observations',
            trigger='cron',
            hour=2,
            minute=30,
            kwargs={'settings': settings},
        )

    # check the links to other sites every 10 minutes, a few at a time, once
    # switched on (link_checker.enabled); a run still going on makes the next
    # wait
    if link_checker_enabled(settings):
        scheduler.add_job(
            check_links,
            id='check_links',
            name='Check the links to other sites',
            trigger='interval',
            minutes=10,
            max_instances=1,
            coalesce=True,
            kwargs={'settings': settings},
        )

    # ask the sites of the videos linked by the texts (YouTube, Vimeo,
    # Dailymotion) what they say of them every 10 minutes, a few at a time, once
    # switched on (video_checker.enabled); a run still going on makes the next
    # wait
    if video_checker_enabled(settings):
        scheduler.add_job(
            check_videos,
            id='check_videos',
            name='Ask about the videos linked by the texts',
            trigger='interval',
            minutes=10,
            max_instances=1,
            coalesce=True,
            kwargs={'settings': settings},
        )

    # keep the suggestions of internal links up to date every 10 minutes, once
    # switched on (link_suggestions.enabled): a full run at the first start,
    # when the rules changed or a month after the last (15 min on production),
    # else the documents edited since; a run still going on makes the next wait
    if link_suggestions_enabled(settings):
        scheduler.add_job(
            suggest_links,
            id='suggest_links',
            name='Update the suggestions of internal links',
            trigger='interval',
            minutes=10,
            max_instances=1,
            coalesce=True,
            kwargs={'settings': settings},
        )

    # run `purge_partner_outings_job` at 1:40, whether the harvest is on or not:
    # it expires the lookup cache; the outings and their tracks are kept
    # forever unless a retention is set (`partners.retention_days`)
    scheduler.add_job(
        partner_outings.purge_partner_outings_job,
        id='purge_partner_outings',
        name='Purge the old partner outings and lookups',
        trigger='cron',
        hour=1,
        minute=40,
        kwargs={'settings': settings},
    )

    # mark the partner sources switched off as disabled, once at the start:
    # the switches (harvest.partners[.<name>].enabled) change with a restart
    scheduler.add_job(
        partner_outings.mark_unconfigured_sources,
        id='mark_unconfigured_partner_sources',
        name='Mark the partner sources switched off as disabled',
        trigger='date',
        kwargs={'settings': settings},
    )

    # TEMPORARY: the backfill of the partner outings, when
    # PARTNERS_BACKFILL_SOURCES is set (delete with the backfill_* files)
    from c2corg_api.jobs.backfill_partner_outings import register_backfill_job

    register_backfill_job(scheduler, settings)

    scheduler.add_listener(exception_listener, EVENT_JOB_ERROR)

    # at exit, unless already stopped (stop_scheduler)
    atexit.register(lambda: scheduler.running and scheduler.shutdown())
    return scheduler


def stop_scheduler(scheduler):
    """Start no new job and wait for the ones in progress to end."""
    if scheduler.running:
        log.info('Stopping: no new job, waiting for the ones in progress')
        scheduler.shutdown(wait=True)
        log.info('Stopped')
