import logging

from c2corg_api.linkcheck.video import REQUESTS_PER_RUN, run
from c2corg_api.models import DBSession

log = logging.getLogger(__name__)


def video_checker_enabled(settings):
    """Tell whether the scheduler asks about the videos (`video_checker.enabled`)."""
    value = str(settings.get('video_checker.enabled', 'false')).strip().lower()
    return value in ('true', '1', 'yes', 'on')


def check_videos(settings):
    """Ask the sites of the due videos linked by the texts what they say of them."""
    requests_per_run = int(
        settings.get('video_checker.requests_per_run') or REQUESTS_PER_RUN
    )
    run(DBSession.get_bind(), requests_per_run)
