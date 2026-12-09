#!/usr/bin/env python
"""Smoke test of a running API, after a deployment.

Usage: c2corg_api_smoke [--revision SHA] [base_url]

`base_url` defaults to http://127.0.0.1:8080 (run it in the API container). Checks
that:
  - /health answers 200 and PostgreSQL, Elasticsearch and Redis are `ok`; with
    `--revision`, that it is the build of that commit (the instance that answers
    runs the image just deployed, not the previous one);
  - /waypoints?limit=1 returns a document (PostgreSQL, through the cache);
  - /search?q=a&limit=1 answers 200 (Elasticsearch, through the API).
Read-only, a handful of requests (the preprod and production rate limit).

Exit status: 0 all good, 1 a check failed (listed on stderr), 2 usage.
"""

import http.client
import json
import sys
import urllib.error
import urllib.request

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

DEFAULT_URL = 'http://127.0.0.1:8080'
TIMEOUT = 30


def get_json(base_url, path):
    """Return `(status, parsed body or None)`; raises `OSError` if unreachable."""
    request = urllib.request.Request(  # nosec B310
        base_url.rstrip('/') + path, headers={'Accept': 'application/json'}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as r:  # nosec B310
            status, body = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read()
    try:
        return status, json.loads(body)
    except ValueError:
        return status, None


def check(base_url, revision=None):
    """Return the list of the problems found (empty: all good)."""
    problems = []

    def call(path):
        try:
            return get_json(base_url, path)
        except (OSError, http.client.HTTPException) as e:
            problems.append(f'{path}: unreachable or incomplete ({e})')
            return None, None

    status, health = call('/health')
    if status is not None:
        if status != 200 or not isinstance(health, dict):
            problems.append(f'/health: status {status}')
        else:
            for component in ('pg', 'es', 'redis'):
                if health.get(component) != 'ok':
                    problems.append(f'/health: {component} is {health.get(component)}')
            version = health.get('version') or ''
            # every character of the shorter one must match (full SHA or abbreviation)
            if revision and not (
                version
                and (version.startswith(revision) or revision.startswith(version))
            ):
                problems.append(
                    f'/health: runs {version or "no version"}, expected {revision}'
                )

    status, waypoints = call('/waypoints?limit=1')
    if status is not None and not (
        status == 200 and isinstance(waypoints, dict) and waypoints.get('documents')
    ):
        problems.append(f'/waypoints?limit=1: status {status}, no document')

    status, _ = call('/search?q=a&limit=1')
    if status is not None and status != 200:
        problems.append(f'/search?q=a&limit=1: status {status}')
    return problems


def main(argv=sys.argv):
    args = argv[1:]
    revision = None
    if args[:1] == ['--revision'] and len(args) >= 2:
        revision, args = args[1], args[2:]
    if len(args) > 1 or any(a.startswith('--') for a in args):
        print(__doc__, file=sys.stderr)
        sys.exit(EXIT_USAGE)
    base_url = args[0] if args else DEFAULT_URL
    problems = check(base_url, revision)
    if problems:
        print(f'Smoke test FAILED on {base_url}:', file=sys.stderr)
        for problem in problems:
            print(f'  - {problem}', file=sys.stderr)
        sys.exit(EXIT_FAILED)
    print(f'Smoke test ok on {base_url}')


if __name__ == '__main__':
    main()
