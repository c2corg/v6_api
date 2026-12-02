#!/bin/sh
# Restores the production dump found in /share (c2corg.YYYY-MM-DD.dump) into the database c2corg.
set -eu

set -- /share/c2corg.*.dump
if [ "$#" -ne 1 ] || [ ! -f "$1" ]; then
  echo "expected exactly one dump named c2corg.YYYY-MM-DD.dump in /share, found: $*" >&2
  exit 1
fi
DUMP=$1

# The schemas which already exist in the new database (public, and those of the PostGIS extensions of
# template_postgis: topology, tiger...) are left out. Any other error (a missing role, an object which
# cannot be created...) stops the anonymization.
EXISTING=$(psql --username "$POSTGRES_USER" --dbname c2corg -XAtc "select string_agg(nspname, '|') from pg_namespace")
pg_restore -l "$DUMP" | grep -v -E " SCHEMA - ($EXISTING) " > /tmp/restore.list
pg_restore --username "$POSTGRES_USER" --dbname c2corg --exit-on-error --use-list /tmp/restore.list "$DUMP"
rm /tmp/restore.list
