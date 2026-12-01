#!/bin/sh
# Writes the anonymized dump in /share. It is written by the postgres user of the container.
set -eu

pg_dump --username "$POSTGRES_USER" --format=custom --create --file /share/c2corg-anonymized.dump c2corg
ls -l /share/c2corg-anonymized.dump
