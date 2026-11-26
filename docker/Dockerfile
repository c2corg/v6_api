FROM docker.io/python:3.15-slim-trixie

ENV DEBIAN_FRONTEND=noninteractive
ENV LC_ALL=en_US.UTF-8

RUN set -x \
    && apt-get update \
    && apt-get -y upgrade \
    && apt-get -y --no-install-recommends install locales \
    && echo "en_US.UTF-8 UTF-8" > /etc/locale.gen \
    && locale-gen en_US.UTF-8 \
    && dpkg-reconfigure locales \
    && /usr/sbin/update-locale LANG=en_US.UTF-8

RUN set -x \
 && apt-get -y purge \
 && apt-get -y --purge autoremove \
 && apt-get clean \
 && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH=/opt/venv/bin:$PATH

# the commit (also the cache key), then git describe --tags --always and the
# committer date (ISO 8601) of the commit, shown by /health (see common.ini.in)
ARG VERSION
ARG GIT_DESCRIBE=""
ARG COMMIT_DATE=""
ENV version=$VERSION \
    git_describe=$GIT_DESCRIBE \
    commit_date=$COMMIT_DATE

WORKDIR /var/www/

ADD project.tar .
# the code stays root's: www-data (docker/scripts/entrypoint.sh) only reads
# it; it writes the control socket of Gunicorn only ($HOME/.gunicorn)
RUN chown -R root:root /var/www \
 && uv sync --frozen --no-dev --no-editable \
 && install -d -o www-data -g www-data /var/www/.gunicorn

EXPOSE 8080
ENTRYPOINT ["./docker/scripts/entrypoint.sh"]

# uvicorn workers, as in production; the composition adds the addresses of
# the load balancers it trusts for X-Forwarded-For (--forwarded-allow-ips)
CMD ["gunicorn", "-k", "uvicorn_worker.UvicornWorker", "-w", "3", "c2corg_api.asgi:app", "-u", "www-data", "-g", "www-data", "-b", ":8080", "--timeout", "120", "--keep-alive", "5"]
