# the Python of the API (docker/Dockerfile)
FROM docker.io/python:3.15-slim-trixie

# the packages of the Debian release, with its security updates: a pinned
# version leaves the archive at the next update and breaks the build (as in
# docker/Dockerfile of the API)
# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl jq libexpat1 tippecanoe \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /usr/local/bin/uv
WORKDIR /app
COPY requirements.txt ./
RUN uv pip install --system --no-cache -r requirements.txt

COPY regions.json build_lines.py links.py match.py reconcile.py upload.py run.sh pytest.ini ./
COPY tests ./tests
RUN chmod +x run.sh

ENV WORK_DIR=/work OUT_DIR=/out
# the steps to run as arguments: osm, match, tiles (all by default)
ENTRYPOINT ["./run.sh"]
