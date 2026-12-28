#!/bin/sh
# The roles which own objects in the production database: the restore gives them their objects back,
# so that the anonymized dump has the same owners and grants as production. No login: this server
# only lives for the time of the anonymization.
# The database is created like the production database, from the template with the PostGIS extensions.
set -eu

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<'SQL'
CREATE ROLE "www-data" NOLOGIN;
CREATE ROLE "tracking" NOLOGIN;
CREATE ROLE "sympa" NOLOGIN;
CREATE DATABASE c2corg TEMPLATE template_postgis OWNER "www-data" ENCODING 'UTF8';
SQL
