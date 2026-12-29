#!/bin/sh
# Builds transport.pmtiles (public transport lines and stops), in three steps:
#
#   osm     downloads the OpenStreetMap extracts, keeps their lines and stops
#   match   gives them the ids of the Navitia lines and stops of the database
#   tiles   builds transport.pmtiles, and uploads it with UPLOAD=1
#
#   ./run.sh                all of them
#   ./run.sh match tiles    after a Navitia import: no download
#
# Each step reads the result of the one before in WORK_DIR (a volume), and
# replaces its own only once complete. Sized for 1 CPU and 1 GB of memory:
# one extract at a time, deleted once read.
#
#   REGIONS       ids of regions.json (default: all); for trials: the map then
#                 only has these regions
#   WORK_DIR      results of the steps (default /work)
#   OUT_DIR       where transport.pmtiles is written (default /out)
#   DATABASE_URL  match: read-only connection to the camptocamp database
#   DRY_RUN=1     match: prints the share of lines and stops matched, writes nothing
#   FORCE=1       match: accepts a share much lower than the last time
#   UPLOAD=1      tiles: uploads the file (see upload.py)
#   KEEP_EXTRACTS=1  osm: keeps the extracts, and reads those already there
set -eu

WORK_DIR="${WORK_DIR:-/work}"
OUT_DIR="${OUT_DIR:-/out}"

step_osm() {
    regions="${REGIONS:-$(jq -r '.[].id' regions.json | tr '\n' ' ')}"
    new="$WORK_DIR/osm.new"
    rm -rf "$new"
    mkdir -p "$new"
    : > "$new/lines.geojsonl"
    : > "$new/stops.geojsonl"

    for region in $regions; do
        url=$(jq -r --arg id "$region" '.[] | select(.id == $id) | .url' regions.json)
        [ -n "$url" ] || { echo "unknown region: $region" >&2; exit 1; }

        echo "== $region"
        extract="$WORK_DIR/$region.osm.pbf"
        if [ -z "${KEEP_EXTRACTS:-}" ] || [ ! -s "$extract" ]; then
            curl -fsSL --retry 3 -o "$extract.part" "$url"
            mv "$extract.part" "$extract"
        fi
        python3 build_lines.py "$extract" "$new/lines.geojsonl" "$new/stops.geojsonl"
        [ -n "${KEEP_EXTRACTS:-}" ] || rm -f "$extract"
    done

    echo "== borders"
    python3 reconcile.py "$new/lines.geojsonl" "$new/stops.geojsonl"
    echo "== links"
    python3 links.py "$new/lines.geojsonl"
    rm -rf "$WORK_DIR/osm"
    mv "$new" "$WORK_DIR/osm"
}

step_match() {
    [ -n "${DATABASE_URL:-}" ] || { echo "DATABASE_URL is not set" >&2; exit 1; }
    if [ "${DRY_RUN:-}" = "1" ]; then
        python3 match.py "$WORK_DIR/osm" "$WORK_DIR/matched" --dry-run
    else
        python3 match.py "$WORK_DIR/osm" "$WORK_DIR/matched"
    fi
}

step_tiles() {
    for layer in lines stops; do
        [ -s "$WORK_DIR/matched/$layer.geojsonl" ] || {
            echo "$WORK_DIR/matched/$layer.geojsonl is missing: run the match step first" >&2
            exit 1
        }
    done
    tippecanoe --force --quiet -o "$OUT_DIR/transport.pmtiles" \
        -Z5 -z14 \
        --drop-densest-as-needed \
        --use-attribute-for-id=fid \
        --temporary-directory="$WORK_DIR" \
        -L lines:"$WORK_DIR/matched/lines.geojsonl" \
        -L stops:"$WORK_DIR/matched/stops.geojsonl"
    ls -l "$OUT_DIR/transport.pmtiles"
    if [ "${UPLOAD:-}" = "1" ]; then
        python3 upload.py "$OUT_DIR/transport.pmtiles"
    fi
}

mkdir -p "$WORK_DIR" "$OUT_DIR"
[ $# -gt 0 ] || set -- osm match tiles
for step in "$@"; do
    case "$step" in
        osm | match | tiles) ;;
        *) echo "unknown step: $step (osm, match, tiles)" >&2; exit 1 ;;
    esac
done
for step in "$@"; do
    echo "=== $step"
    "step_$step"
done
