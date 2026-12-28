# Documentation for "Mobilité douce" made by Smart/Origin

This documentation concerns the **"Public Transport Access"** box code, which appears on the camp to camp routes

⚠️ S/O added a .env to the backend. 

```sh
v6_api/.env.template #rename it into .env
```

Variables defined in the above file must be available at runtime for the scripts to execute correctly.
One can either source the env file, or update the compose configuration to include them in the api container runtime (this is the production approach).

If you haven't already, update the database with Alembic (this will create the missing tables and fields) :
```bash
alembic upgrade head   # in the venv, or: uv run alembic upgrade head
```

## "Show Nearby Stops" section

This section is used to search for public transport stops around 'access' waypoints.
The public transport data comes from an external API called Navitia, which is stored in the CamptoCamp database.

**IF YOU DON'T HAVE ANY RESULT ON THE "Public Transports Access" section** : this means that your imported database does not contain Navitia data.
To populate it, run the command `update_navitia_stopareas` (`c2corg_api/scripts/navitia/update_stopareas.py`) in the API container,
where `NAVITIA_API_KEY`, `MAX_DISTANCE_WAYPOINT_TO_STOPAREA`, `WALKING_SPEED` and `MAX_STOP_AREA_FOR_1_WAYPOINT` are set:

```sh
update_navitia_stopareas production.ini --limit 20 --dry-run   # try it: 20 waypoints, save nothing
update_navitia_stopareas production.ini                        # all the access waypoints of France
update_navitia_stopareas production.ini --area 14328           # Isère only (useful for local dev)
update_navitia_stopareas production.ini --map-only             # only the stops and lines of the map (below)
update_navitia_stopareas production.ini --map-only --map-coverages fr-se   # the same, one region (about 300 calls)
```

The run on the whole of France also saves all the stops and lines of the regions of the public
transport map (tables `navitia_map_stops` and `navitia_map_lines`), with their Navitia ids: the map
is then made again from them, see [transport_tiles/README.md](transport_tiles/README.md).

In production, run it after the yearly timetable change (mid-December) and once the summer lines are
published (early July). Its Navitia calls are not counted in the daily budget of the API (below): it
prints them. The stops are replaced in one transaction at the end; a waypoint whose calls failed keeps
its stops, and nothing is saved above 5 % of failures (`--max-failures`).

### Files created / used for this section :

FRONT-END :

`c2c_ui/src/views/document/utils/boxes/TransportsBox.vue` => Parent view of the section


`c2c_ui/src/views/document/RouteView.vue`=> View that call TransportsBox and IsReachableByPublicTransportsBox

`c2c_ui/src/views/document/utils/boxes/NearbyStopsSection.vue` => Features for nearby stops

`c2c_ui/src/views/document/utils/boxes/IsReachableByPublicTransportsBox.vue`=> Displays the small card on the left to indicate if there is at least one transport uploaded by the database for this route

`c2c_ui/src/components/map/OlMap.vue` => Map-related features

`c2c_ui/src/components/map/map-utils.vue` => Map Objects Style

`c2c_ui/src/js/apis/transport-service.js` => Calls the backend to get results from the database

`c2c_ui/src/assets/img/boxes/...` => Images

<br/>
BACK-END :

`v6_api/c2corg_api/models/waypoint_stoparea.py` => waypoint_stoparea class

`v6_api/c2corg_api/models/stoparea.py` => stoparea class

`v6_api/c2corg_api/views/waypoint_stoparea.py` => waypoint_stoparea endpoints

`v6_api/c2corg_api/views/stoparea.py` => stoparea waypoints

`v6_api/c2corg_api/__init__.py` => add a event : after each access waypoint created on C2C, the nearby stops are requested

`v6_api/alembic_migration/versions/bb61456d557f_create_stops_and_waypoints_stops.py`=> Creates the stops and waypoints_stops tables

`v6_api/c2corg_api/__init__.py`=> sqlalchemy event (it's like db trigger) : after each access waypoint insert, we request Navitia


## "Plan a trip" section

This section is used to plan a trip by calling the Navitia API.
Unlike the previous section, we don't store the results in the database; we query Navitia directly by launching a query from the backend.
This section uses the `calculated_duration` attribute of the routes (in days), computed by the API each
time a route is saved (`calculate_route_duration` in `c2corg_api/__init__.py`: DIN 33466 for walking
activities, difficulties and approach for climbing; none when under 30 min or over 18 h).

To initialize it for the routes saved before (an imported database), or to compute it again after a
change of the formula, run the command `compute_route_durations` in the API container:

```sh
compute_route_durations production.ini --dry-run   # count the durations that change, save nothing
compute_route_durations production.ini
```

Files created / used :

FRONT-END :

`c2c_ui/src/views/document/utils/boxes/TransportsBox.vue` => Parent view of the section

`c2c_ui/src/views/document/utils/boxes/PlanATripSection.vue` => Features for planning a trip

`c2c_ui/src/js/apis/navitia-service.js` => Navitia's call on the back

`c2c_ui/src/components/map/OlMap.vue` => Map-related features

`c2c_ui/src/components/map/map-utils.vue` => Map Objects Style

`c2c_ui/src/assets/img/boxes/... (images)` => Images

<br/>
BACK-END :

`v6_api/c2corg_api/views/navitia.py` => Call Navitia API

`v6_api/c2corg_api/__init__.py` => add a event : after each route created on C2C, the calculated_duration is calculed

`v6_api/alembic_migration/versions/6b40cb9c7c3d_add_calculated_duration_to_routes.py` => Add calculated_duration in DB, on routes objects

`v6_api/c2corg_api/__init__.py`=> sqlalchemy event (it's like db trigger) : after each route insert, we calculate the duration


## Lot 3 - Itinévert



****FRONT-END****

`c2c_ui/src/components/itinevert/*` : 
- **ItinevertBanner.vue** => The banner of the Itinevert tool
- **ItinevertFilterView.vue** => The view displayed when too much routes are found when searching for routes in a mountain range
- **ItinevertLoadingView.vue** => The view displayed when loading is needed in Itinévert (mostly isochrone/journey queries)
- **ItinevertNoResultView.vue** => The view displayed when no results were found. Errors from API can also be seen in this view.
- **ItinevertPageSelector.vue** => The pagination widget used for Itinévert since we can't rely on existing one (that is based on URL only)
- **ItinevertResultView.vue** => Similar to DocumentsView, display the results on the map
- **ItinevertWizard.vue** => The form for Itinévert, as well as the logic that orchestrate view display

`c2c_ui/src/components/generic/inputs` : 
- **InputRadioButton.vue** => Input for radio buttons
- **InputAddress.vue** => Input for address, supports geolocation from browser as well as loading user address from its profile. Uses photon API.
- **InputAutocomplete.vue** => Autocomplete input

`c2c_ui/src/views/portal` : 
- **ItinevertView.vue** : The root component for Itinévert

`c2c_ui/src/assets/img/itinevert/banner-img/*` :
- any images here will be shown randomly as a banner in Itinévert tool

`c2c_ui/src/js/apis` : 
- **itinevert-service.js** : The service for Itinévert dedicated route calls
- **navitia-service.js** : The service for Navitia API calls

****BACK-END****

`v6_api/c2corg_api/views/navitia.py` :
- calls to Navitia API (**isochrone**, **journey with coverage**), **job handling** for journey queries

`v6_api/c2corg_api/views/route.py` :
- add **/reachableroute** route to get routes that have an access waypoint that is associated to a waypoint stop area

`v6_api/c2corg_api/views/waypoint.py` :
- add **/reachablewaypoints** route to get access waypoints that are associated to a waypoint stop area

`v6_api/c2corg_api/views/coverage.py` : 
- the coverage lookups: **/getcoverage** (a point) and **/getpolygoncoverage** (a polygon)

`v6_api/c2corg_api/models/coverage.py` : 
- model for coverages (`NavitiaCoverage`, table `guidebook.navitia_coverages`): reference data, not documents

`v6_api/alembic_migration/versions/97e65791be32_navitia_coverages.py`:
- moves the coverages out of the documents (they were documents of type `v` before)

***
Command `update_navitia_coverages` (`c2corg_api/scripts/navitia/update_coverages.py`) :

**When to run** 

Everytime Navitia updates its coverage for France.

**Where to run**

In the API container, with `NAVITIA_API_KEY` set:

```sh
update_navitia_coverages production.ini --dry-run   # read and show them, save nothing
update_navitia_coverages production.ini
```

**What does it do**

- Get each coverage of France from the Navitia `/coverage/{region}` API, with its whole shape (all its polygons)
- Replace the coverages in the database, in one transaction, only if every coverage could be read

**Purpose of this script**

Coverages are stored in database so that we don't have to call Navitia API every time we want to get coverage.

Finding the coverage is mandatory for **/isochrone** Navitia calls, and give better results for **/journey** Navitia calls

**Volumetry**

There are only five coverages for France :
- fr-se
- fr-ne
- fr-sw
- fr-nw
- fr-idf

## Navitia budget of the API

The Navitia key is paid per request. Every call the API makes to Navitia (`navitia_get` in
`c2corg_api/views/navitia.py`: journeys, isochrones, the Itinevert jobs) is counted per day (UTC) in
Redis. Two environment variables of the API container, as `NAVITIA_API_KEY`:

- `NAVITIA_DAILY_BUDGET` (default 5000): over it, the calls are refused with a 503
  (`navitia_budget_exceeded`, with a `Retry-After` header) until the end of the day.
- `NAVITIA_ENABLED`: `false` switches Navitia off (503 `navitia_disabled`).

When the calls cannot be counted (Redis unavailable), they are refused (503
`navitia_budget_unavailable`): the cost comes first. The API logs a line containing
`NAVITIA_BUDGET` at 80 % of the budget (warning), when the budget is reached and when Redis is
unavailable (error): the Grafana alert counts these lines.

The timetables of the public transport map (`/transport/...`) are counted too, and have a lower limit
of their own, `TRANSPORT_MAX_NAVITIA_REQUESTS_PER_DAY` (default 1000 a day), so that they leave some
for the searches. They are kept 7 days (`TRANSPORT_CACHE_SECONDS`). Only the lines and stops imported
in the database are asked, and at most 100 calls a day for a client address
(`rate_limiting.timetable_limit`): one visitor cannot use the whole budget.

The stop area lookups made when an access waypoint is saved are counted too: refused, the
waypoint is saved without them, and they are made again at its next save.
