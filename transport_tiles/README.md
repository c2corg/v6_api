# Public transport tiles

Builds `transport.pmtiles`, the public transport lines and stops drawn on the map. A click on one of
them shows its timetable.

- **OpenStreetMap** gives the drawing: where the lines go, where they stop (free).
- **Navitia** gives the timetables (paid per call). They are asked by the API when someone clicks, and
  kept 7 days.
- This job links the two: it looks for the Navitia id of each line and stop of OpenStreetMap, and
  writes it in the tiles. A click then costs **one** call to Navitia, none if someone looked at the
  same line or stop, for the same week, in the last 7 days. What has no id shows "Unknown timetable", and
  costs nothing: better no timetable than the one of another line.

## The steps

| Step | What it does | Calls Navitia | Downloads |
|---|---|---|---|
| `update_navitia_stopareas` (API) | saves the stops and lines of Navitia in the database | yes | |
| `osm` | keeps the lines and stops of the OpenStreetMap extracts | | 2.4 GB |
| `match` | gives them their Navitia id | | |
| `tiles` | builds `transport.pmtiles`, and uploads it with `UPLOAD=1` | | |

Run them twice a year, when the timetables change (mid-December, early July), Navitia first. Each step
keeps its result in the volume `/work`: after a new Navitia import, `match tiles` is enough.

```sh
docker build -t transport-tiles transport_tiles
docker run --rm --memory 1g --cpus 1 -e DATABASE_URL=postgresql://user:password@host/c2corg \
    -v transport-work:/work -v "$PWD/out:/out" transport-tiles              # all the steps
docker run --rm ... transport-tiles match tiles                             # without downloading
docker run --rm ... -e DRY_RUN=1 transport-tiles match                      # only print the share matched
docker run --rm ... -e REGIONS=rhone-alpes transport-tiles                  # a trial on one region
```

With one region, import only its Navitia coverage, to pay less: `update_navitia_stopareas production.ini
--map-only --map-coverages fr-se` (about 300 calls).

The other variables (`FORCE`, `UPLOAD`...) are at the top of
[run.sh](run.sh), those of the upload in [upload.py](upload.py). Tests:
`docker run --rm --entrypoint python3 transport-tiles -m pytest tests`.

A step that fails keeps its former result. `match` also refuses a result with 10 points fewer lines or
stops matched than the last one: an incomplete import must not remove the timetables from the map.

## What is in the tiles

- `lines`: one feature per line, both directions together: `ref`, `name`, `network`, `operator`,
  `colour`, `website`, `network_website`, `from`, `to`, `mode`, `rels` (OSM relations), and
  `opening_hours`, `seasonal`, `interval`, `service` when OSM has them. `website` is the page of the line,
  left out when it does not exist any more ([links.py](links.py)): to be corrected in OpenStreetMap.
- `stops`: `name`, and the `lines` and `modes` that serve them. The stops of Navitia near an access
  waypoint that OSM does not have are added (`source=navitia`).
- both: `navitia_id`, when they have a timetable.

Lines closed or not open yet are left out. How a line or a stop is matched: top of [match.py](match.py).

## Resources

Everything runs with 1 CPU and 1 GB of memory (the `osm` step uses all of it). Measured on Rhône-Alpes
(531 MB extract): 1615 lines, 25255 stops, a 19 MB file, 6 minutes. For the six regions, by
extrapolation: about 30 minutes and 85 MB; 60 MB of results per region of that size stay in `/work`.

osmium-tool is not used on purpose: it needs over 1 GB for the ids of the nodes, scattered over a wide
range. `build_lines.py` reads them in windows of ids (`NODE_ID_WINDOW`).
