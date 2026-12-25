"""The settings which make the harvest smaller, for a test environment.

Each is empty in production: every station, and the observations of 30 days.
"""

from datetime import timedelta


def chosen(settings, key, sources):
    """Return the sources listed by the setting (comma separated), else all."""
    wanted = {s.strip() for s in str((settings or {}).get(key, '')).split(',')}
    wanted.discard('')
    return [s for s in sources if s in wanted] if wanted else list(sources)


def retention(settings):
    """Return `weather_stations.retention_days`, None if not set (the default)."""
    value = str((settings or {}).get('weather_stations.retention_days', '')).strip()
    return timedelta(days=int(value)) if value else None
