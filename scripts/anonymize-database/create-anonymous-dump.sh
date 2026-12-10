#!/bin/sh
# Writes the anonymized dump in /share. It is written by the postgres user of the container, under a
# temporary name first: c2corg-anonymized.dump only appears once the dump is complete.
set -eu

OUT=/share/c2corg-anonymized.dump
rm -f "$OUT.partial"
pg_dump --username "$POSTGRES_USER" --format=custom --create --file "$OUT.partial" c2corg
mv "$OUT.partial" "$OUT"
ls -l "$OUT"
