import logging
import os

from sqlalchemy import engine_from_config, event, exc, text
from sqlalchemy.pool import Pool

from c2corg_api.models import DBSession
from c2corg_api.models.document import DocumentGeometry
from c2corg_api.models.route import Route

log = logging.getLogger(__name__)


def create_app(settings):
    """Return the FastAPI application of the API, configured by `settings`."""
    # imported here, not with the package: the processes importing it without
    # serving the API (the scheduler, the syncer, the scripts) keep their
    # memory (FastAPI, the views, Redis...)
    from c2corg_api.caching import configure_caches
    from c2corg_api.search import configure_es_from_config, get_queue_config
    from c2corg_api.security.roles import check_secrets
    from c2corg_api.view_count import ViewCounter
    from c2corg_api.views import configure_cors_policy

    # Configure SQLAlchemy
    engine = engine_from_config(settings, 'sqlalchemy.', hide_parameters=True)
    DBSession.configure(bind=engine)

    check_secrets(settings)

    # Configure ElasticSearch
    configure_es_from_config(settings)

    # the allowed CORS origins, read by web.cors for each request
    configure_cors_policy(settings)

    configure_caches(settings)
    # imported here: the view modules need the package initialized
    from c2corg_api.markdown import configure_parser
    from c2corg_api.views.license import configure_license
    from c2corg_api.views.markdown import configure_image_url
    from c2corg_api.views.navitia import configure_jobs_redis

    configure_jobs_redis(settings)
    configure_image_url(settings)
    configure_parser(settings)
    configure_license(settings)

    # imported here: the FastAPI routes import the views, which need the
    # package initialized
    from c2corg_api.app import Registry, create_fastapi_app

    registry = Registry(
        settings,
        queue_config=get_queue_config(settings),
        view_counter=ViewCounter.from_settings(settings),
        feed_admin_user_account_id=_account_id(settings, 'feed.admin_user_account'),
        anonymous_user_id=_account_id(settings, 'guidebook.anonymous_user_account'),
    )
    return create_fastapi_app(settings, registry)


def _account_id(settings, name):
    """Return the id of the account of a setting, or None."""
    value = settings.get(name)
    return int(value) if value else None


# validate db connection before using it
@event.listens_for(Pool, 'checkout')
def ping_connection(dbapi_connection, connection_record, connection_proxy):
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute('SELECT 1')
    except Exception as e:
        # raise DisconnectionError - pool will try
        # connecting again up to three times before raising.
        raise exc.DisconnectionError() from e
    cursor.close()


def delete_waypoint_stopareas(connection, waypoint_id):
    # Delete existing stopareas for waypoint
    delete_relation_query = text(
        """
        DELETE FROM guidebook.waypoints_stopareas
        WHERE waypoint_id = :waypoint_id
    """
    )

    connection.execute(
        delete_relation_query,
        {
            'waypoint_id': waypoint_id,
        },
    )


def link_existing_stop(connection, stop_id, waypoint_id, distance_km):
    """Link a waypoint to a stop area already saved, to every line of it.

    A stop area has a row per line: linked to one row only, the waypoint
    would show one of its lines.
    """
    connection.execute(
        text(
            """
            INSERT INTO guidebook.waypoints_stopareas
            (stoparea_id, waypoint_id, distance)
            SELECT stoparea_id, :waypoint_id, :distance_km
            FROM guidebook.stopareas
            WHERE navitia_id = :stop_id
        """
        ),
        {'stop_id': stop_id, 'waypoint_id': waypoint_id, 'distance_km': distance_km},
    )


# Timeout (seconds) of each Navitia request made while saving a waypoint: the
# save waits for them, so a Navitia outage must not block it indefinitely.
NAVITIA_TIMEOUT = 30


def _counted_navitia_get(url, **kwargs):
    """Call Navitia, counted in the daily budget of the calls (views.navitia)."""
    # imported here: c2corg_api.views imports this package
    import requests

    from c2corg_api.views.navitia import consume_navitia_budget

    consume_navitia_budget()
    return requests.get(url, timeout=NAVITIA_TIMEOUT, **kwargs)


@event.listens_for(DocumentGeometry, 'after_insert')
@event.listens_for(DocumentGeometry, 'after_update')
def process_new_waypoint(mapper, connection, geometry):
    """Find the public transports of a waypoint, when the Navitia budget allows."""
    from c2corg_api.httpexceptions import HTTPServiceUnavailable

    try:
        _find_public_transports(connection, geometry)
    except HTTPServiceUnavailable as e:
        # the waypoint is saved with the stops it had (they are replaced only
        # once all the calls are made), searched again at its next save
        log.warning(
            'Public transports of waypoint %d not searched: %s',
            geometry.document_id,
            e.detail,
        )


def _find_public_transports(connection, geometry):
    """Find the public transports of a newly inserted waypoint.

    Processes a new waypoint to find its public transports after
    inserting it into documents_geometries.
    """
    # When GHCI runs without access to GH secrets
    # (eg. for PR triggered by dependabot)
    # return immediatly by matching test key from .env
    api_key = os.getenv('NAVITIA_API_KEY')
    if api_key == 'test-key':
        return

    # Check if document is a waypoint
    waypoint_id = geometry.document_id

    document_type = connection.execute(
        text(
            """
        SELECT type FROM guidebook.documents
        WHERE document_id = :waypoint_id
    """
        ),
        {'waypoint_id': waypoint_id},
    ).scalar()

    if document_type != 'w':
        return

    log.debug('Entering process_new_waypoint callback')
    max_distance_waypoint_to_stoparea = int(
        os.getenv('MAX_DISTANCE_WAYPOINT_TO_STOPAREA')
    )
    walking_speed = float(os.getenv('WALKING_SPEED'))
    max_stop_area_for_1_waypoint = int(os.getenv('MAX_STOP_AREA_FOR_1_WAYPOINT'))
    max_duration = int(max_distance_waypoint_to_stoparea / walking_speed)

    # increase number of retrieved stop areas,
    # to get more choices (just like the bash script)
    max_stop_area_fetched = max_stop_area_for_1_waypoint * 3

    waypoint_type = connection.execute(
        text(
            """
        SELECT waypoint_type FROM guidebook.waypoints
        WHERE document_id = :waypoint_id
    """
        ),
        {'waypoint_id': waypoint_id},
    ).scalar()

    if waypoint_type != 'access':
        return

    log.info('Waypoint Navitia processing with ID: %d', waypoint_id)

    # Get waypoint coordinates
    lon_lat = connection.execute(
        text(
            """
        SELECT ST_X(ST_Transform(geom, 4326))
            || ','
            || ST_Y(ST_Transform(geom, 4326))
        FROM guidebook.documents_geometries
        WHERE document_id = :waypoint_id
    """
        ),
        {'waypoint_id': waypoint_id},
    ).scalar()

    if not lon_lat:
        log.warning('Coordinates not found for waypoint %d', waypoint_id)
        return

    lon, lat = lon_lat.strip().split(',')

    # Navitia request - get more stop areas to filter
    places_url = f'https://api.navitia.io/v1/coord/{lon};{lat}/places_nearby'
    places_params = {
        'type[]': 'stop_area',
        'count': max_stop_area_fetched,  # more stop areas than kept, to choose from
        'distance': max_distance_waypoint_to_stoparea,
    }
    navitia_headers = {'Authorization': api_key}

    places_response = _counted_navitia_get(
        places_url,
        headers=navitia_headers,
        params=places_params,
    )
    places_data = places_response.json()

    if 'places_nearby' not in places_data or not places_data['places_nearby']:
        log.info(
            'No Navitia stops found for the waypoint %d; \
                  deleting previously registered stops',
            waypoint_id,
        )
        delete_waypoint_stopareas(connection, waypoint_id)
        return

    # --- NEW : Filter by diversity of transports (just like bash script) ---
    selected_stops = []
    known_transports = set()
    selected_count = 0

    # Treat stopareas in order (already sorted by distance using Navitia)
    for place in places_data['places_nearby']:
        if place.get('embedded_type') != 'stop_area':
            continue

        if selected_count >= max_stop_area_for_1_waypoint:
            break

        stop_id = place['id']

        # Get informations of stopareas to know its transports
        stop_info_url = f'https://api.navitia.io/v1/places/{stop_id}'
        stop_info_response = _counted_navitia_get(
            stop_info_url, headers=navitia_headers
        )
        stop_info = stop_info_response.json()

        if 'places' not in stop_info or not stop_info['places']:
            continue

        # Extract transports from its stoparea
        current_stop_transports = set()
        for line in stop_info['places'][0]['stop_area'].get('lines', []):
            mode = line.get('commercial_mode', {}).get('name', '')
            code = line.get('code', '')
            transport_key = '%s %s', mode, code
            current_stop_transports.add(transport_key)

        # Check if this stoparea can bring new transports
        new_transport_found = bool(current_stop_transports - known_transports)

        # If stoparea brings at least one new transport, select it
        if new_transport_found:
            place['stop_info'] = stop_info
            selected_stops.append(place)
            known_transports.update(current_stop_transports)
            selected_count += 1

    log.info(
        'Selected %d stops out of %d for waypoint %d',
        selected_count,
        len(places_data['places_nearby']),
        waypoint_id,
    )

    # the walking distances first: all the calls to Navitia are made before the
    # stops of the waypoint are replaced, so that a call refused (the Navitia
    # budget) keeps the stops it had
    walked_stops = []
    for place in selected_stops:
        stop_id = place['id']

        # Get the travel time by walking - use same parameters as bash script
        journey_url = 'https://api.navitia.io/v1/journeys'
        journey_params = {
            'to': f'{lon};{lat}',
            'walking_speed': walking_speed,
            'max_walking_direct_path_duration': max_duration,
            'direct_path_mode[]': 'walking',
            'from': stop_id,
            'direct_path': 'only_with_alternatives',
        }

        journey_response = _counted_navitia_get(
            journey_url,
            headers=navitia_headers,
            params=journey_params,
        )
        journey_data = journey_response.json()

        if 'error' in journey_data:
            continue

        # Get the walk duration
        if 'journeys' not in journey_data or not journey_data['journeys']:
            continue

        duration = journey_data['journeys'][0].get('duration', 0)
        # Navitia may answer a walk longer than max_walking_direct_path_duration
        if duration > max_duration:
            continue

        # Convert to distance
        walked_stops.append((place, round((duration * walking_speed) / 1000, 2)))

    log.info('Deleting previously registered stops')
    delete_waypoint_stopareas(connection, waypoint_id)

    # Only treat selected stopareas
    for place, distance_km in walked_stops:
        stop_id = place['id']
        stop_name = place['name']
        lat_stop = place['stop_area']['coord']['lat']
        lon_stop = place['stop_area']['coord']['lon']

        # Check if stop already exists
        existing_stop_query = text(
            """
            SELECT stoparea_id FROM guidebook.stopareas
            WHERE navitia_id = :stop_id LIMIT 1
        """
        )
        existing_stop_id = connection.execute(
            existing_stop_query, {'stop_id': stop_id}
        ).scalar()

        if not existing_stop_id:
            stop_info = place['stop_info']

            for line in stop_info['places'][0]['stop_area'].get('lines', []):
                line_full_name = line.get('name', '')
                line_name = line.get('code', '')
                operator_name = line.get('network', {}).get('name', '')
                mode = line.get('commercial_mode', {}).get('name', '')

                # Create a new stop and its relation with waypoint
                insert_stoparea_query = text(
                    """
                    WITH new_stoparea AS (
                        INSERT INTO guidebook.stopareas
                        (navitia_id, stoparea_name, line, operator, geom)
                        VALUES (:stop_id, :stop_name, :line, :operator,
                                ST_Transform(
                                    ST_SetSRID(
                                        ST_MakePoint(
                                            :lon_stop,
                                            :lat_stop
                                        ), 4326
                                    ),3857
                                )
                        )
                        RETURNING stoparea_id
                    )
                    INSERT INTO guidebook.waypoints_stopareas
                    (stoparea_id, waypoint_id, distance)
                    SELECT stoparea_id, :waypoint_id, :distance_km
                    FROM new_stoparea
                """
                )

                connection.execute(
                    insert_stoparea_query,
                    {
                        'stop_id': stop_id,
                        'stop_name': stop_name,
                        'line': f'{mode} {line_name} - {line_full_name}',
                        'operator': operator_name,
                        'lon_stop': lon_stop,
                        'lat_stop': lat_stop,
                        'waypoint_id': waypoint_id,
                        'distance_km': distance_km,
                    },
                )
        else:
            link_existing_stop(connection, stop_id, waypoint_id, distance_km)

    log.info('Stops of waypoint %d saved', waypoint_id)


# pylint: disable=too-complex,too-many-branches,too-many-statements

# ESTIMATED DURATION OF A ROUTE (routes.calculated_duration, in days)
#
# Used by "Plan a trip" (c2c_ui PlanATripSection) to propose a way back by
# public transport. Computed here each time a route is saved; the command
# compute_route_durations computes it for the routes saved before (initial
# load, change of the formula). It replaces the PL/pgSQL functions of
# scripts/public_transport/calcul_duration_for_routes.sh (until 2026-12).
#
# Inputs: activities, route_length (m), height_diff_up and height_diff_down
# (m), height_diff_difficulties (m). height_diff_access is not used.
# Rule: a missing elevation (up or down) equals the other one.
#
# Non-climbing activities (hiking, snowshoeing, skitouring, mountain_biking,
# any other one with the hiking parameters): DIN 33466 standard.
#   dh = length (km) / v               horizontal part (hours)
#   dv = up / a + down / d             vertical part (hours)
#   duration = dv + dh / 2   if dh < dv
#              dv / 2 + dh   otherwise
#   with v (km/h), a (m/h up), d (m/h down) per activity, as specified
#   (_get_activity_parameters).
#
# Climbing activities (_get_climbing_activities), with vDiff = 50 m/h in the
# difficulties:
#   case 1, no height of the difficulties: "the whole route is climbing,
#     without approach": duration = up / vDiff ("Dg = dTotal / vDiff");
#   case 2: tDiff = dDiff / vDiff; the approach climbs dApp = up - dDiff and
#     its time tApp is "computed as the walking duration of a route, with the
#     elevation dApp of the approach instead of the total" (DIN 33466 with the
#     hiking parameters, and the descent of the route);
#     duration = max(tDiff, tApp) + 0.5 * min(tDiff, tApp);
#     a height of the difficulties above the whole ascent is incoherent: none.
#
# Several activities: the shortest duration. Out of bounds (under 30 min or
# over 18 h) or no usable data: none.
#
# Differences with the former SQL: the SQL did not take a missing ascent from
# the descent, and counted the approach height again where the descent of the
# route is counted here.
#
# How far these estimates are from practice (climbing above all):
# c2corg/v6_api#3019.


@event.listens_for(Route, 'after_insert')
@event.listens_for(Route, 'after_update')
def calculate_route_duration(mapper, connection, route):
    """Calculate the estimated duration of a route after an insert or update.

    The same computation as the command compute_route_durations, which
    initializes the durations of all the routes.
    """
    log.info('Calculating duration for route ID: %d', route.document_id)
    _update_route_duration(connection, route.document_id, compute_route_duration(route))


def compute_route_duration(route):
    """Return the estimated duration of a route, in days, or None.

    `route` has the attributes document_id, activities, route_length,
    height_diff_up, height_diff_down and height_diff_difficulties.
    """
    activities = route.activities if route.activities is not None else []
    height_diff_up, height_diff_down = _normalize_height_differences(route)

    # the shortest duration over the activities
    min_duration = _calculate_min_duration_for_activities(
        route, activities, height_diff_up, height_diff_down, route.document_id
    )
    return _validate_and_convert_duration(min_duration, route.document_id)


def _normalize_height_differences(route):
    """Make the elevations equal when only one of them is set."""
    height_diff_up = route.height_diff_up
    height_diff_down = route.height_diff_down

    # a missing elevation equals the other one
    if height_diff_down is None and height_diff_up is not None:
        height_diff_down = height_diff_up
    elif height_diff_up is None and height_diff_down is not None:
        height_diff_up = height_diff_down

    return height_diff_up, height_diff_down


def _get_climbing_activities():
    """Return the activities considered as climbing."""
    return [
        'rock_climbing',
        'ice_climbing',
        'mountain_climbing',
        'snow_ice_mixed',
        'via_ferrata',
        'paragliding',
        'slacklining',
    ]


def _calculate_min_duration_for_activities(
    route, activities, height_diff_up, height_diff_down, route_id
):
    """Calculate the minimum duration over all activities."""
    min_duration = None
    climbing_activities = _get_climbing_activities()

    for activity in activities:
        if activity in climbing_activities:
            dm = _calculate_climbing_duration(
                route, height_diff_up, height_diff_down, route_id, activity
            )
        else:
            dm = _calculate_standard_duration(
                activity, route, height_diff_up, height_diff_down, route_id
            )

        if dm is not None and (min_duration is None or dm < min_duration):
            min_duration = dm

    return min_duration


def _calculate_climbing_duration(
    route, height_diff_up, height_diff_down, route_id, activity
):
    """Compute the duration of a climbing activity."""
    v_diff = 50.0  # Climbing ascent speed for difficulties (m/h)

    h = float(route.route_length if route.route_length is not None else 0) / 1000  # km
    dp = float(height_diff_up if height_diff_up is not None else 0)  # m
    dn = float(height_diff_down if height_diff_down is not None else 0)  # m

    difficulties_height = getattr(route, 'height_diff_difficulties', None)

    # CASE 1: difficulties height is not provided
    if difficulties_height is None or difficulties_height <= 0:
        # "the whole route is climbing, without approach":
        # "Dg = dTotal / vDiff"
        if dp <= 0:
            return None  # No usable data for calculation

        dm = dp / v_diff
        log.info(
            'Calculated climbing route duration for route %d \
            (activity %s, no difficulties_height): %0.2f hours',
            route_id,
            activity,
            dm,
        )
        return dm

    # CASE 2: difficulties height is provided
    d_diff = float(difficulties_height)

    # Consistency check
    if dp > 0 and d_diff > dp:
        log.info(
            'Route %d: Inconsistent difficulties_height (%fm) > \
            height_diff_up ( %fm). Returning NULL.',
            route_id,
            d_diff,
            dp,
        )
        return None

    # Compute time for difficulties: "tDiff = dDiff / vDiff"
    t_diff = d_diff / v_diff

    # Compute approach height: always dTotal - dDiff (height_diff_access is
    # not used)
    d_app = max(dp - d_diff, 0)

    # Compute approach time: "computed as the walking duration of a route,
    # with the elevation dApp of the approach instead of the total"
    if d_app > 0:
        t_app = _calculate_approach_time(h, d_app, dn)
    else:
        t_app = 0

    # Final calculation according to rule:
    #   max(t\_diff, t\_app) + 0.5 * min(t\_diff, t\_app)
    dm = max(t_diff, t_app) + 0.5 * min(t_diff, t_app)

    log.info(
        'Calculated climbing route duration for route \
        %d (activity %s): %.2f hours (t_diff=%.2f, t_app=%.2f)',
        route_id,
        activity,
        dm,
        t_diff,
        t_app,
    )
    return dm


def _calculate_approach_time(h, d_app, dn):
    """Calculate the approach time for climbing using the DIN 33466 formula."""
    # Parameters for the approach (hiking)
    v = 5.0  # km/h (horizontal speed)
    a = 300.0  # m/h (ascent rate)
    d = 500.0  # m/h (descent rate)

    # Horizontal component of the approach
    dh_app = h / v
    # Vertical component of the approach (ascent + descent)
    dv_app = (d_app / a) + (dn / d)

    # Apply the DIN 33466 formula for approach time
    if dh_app < dv_app:
        t_app = dv_app + (dh_app / 2)
    else:
        t_app = (dv_app / 2) + dh_app

    return t_app


def _get_activity_parameters(activity):
    """Return the speeds of an activity, as specified: (v, a, d).

    v: horizontal speed (km/h), a: ascent rate (m/h), d: descent rate (m/h).
    The other activities get the hiking speeds.
    """
    parameters = {
        'hiking': (5.0, 300.0, 500.0),
        'snowshoeing': (4.5, 250.0, 400.0),
        'skitouring': (5.0, 300.0, 1500.0),
        'mountain_biking': (15.0, 250.0, 1000.0),
    }
    return parameters.get(activity, (5.0, 300.0, 500.0))


def _calculate_standard_duration(
    activity, route, height_diff_up, height_diff_down, route_id
):
    """Calculate the duration of non-climbing activities (DIN 33466).

    Calculate duration for standard (non-climbing) activities
    according to DIN 33466.
    """
    v, a, d = _get_activity_parameters(activity)

    h = float(route.route_length if route.route_length is not None else 0) / 1000  # km
    dp = float(height_diff_up if height_diff_up is not None else 0)  # m
    dn = float(height_diff_down if height_diff_down is not None else 0)  # m

    dh = h / v  # duration based on horizontal distance
    dv = (dp / a) + (dn / d)  # duration based on elevation changes

    # Final duration in hours according to DIN 33466
    if dh < dv:
        dm = dv + (dh / 2)
    else:
        dm = (dv / 2) + dh

    log.info(
        f'Calculated standard route duration for route {route_id} \
        (activity {activity}): {dm:.2f} hours'
    )
    return dm


def _validate_and_convert_duration(min_duration, route_id):
    """Validate the calculated duration and convert it to days."""
    min_duration_hours = 0.5  # 30 minutes
    max_duration_hours = 18.0  # 18 hours

    if (
        min_duration is None
        or min_duration < min_duration_hours
        or min_duration > max_duration_hours
    ):
        if min_duration is None:
            min_duration_str = 'None'
        else:
            min_duration_str = f'{min_duration:0.2f}'
        log.info(
            'Route %d: Calculated duration (min_duration=%s) is out of bounds \
            (min=%fh, max=%fh) or NULL. Setting duration to NULL.',
            route_id,
            min_duration_str,
            min_duration_hours,
            max_duration_hours,
        )
        return None

    return min_duration / 24.0


def _update_route_duration(connection, route_id, calculated_duration_in_days):
    """Update the calculated duration in the database."""
    connection.execute(
        text(
            """
        UPDATE guidebook.routes
        SET calculated_duration = :duration
        WHERE document_id = :route_id
    """
        ),
        {'duration': calculated_duration_in_days, 'route_id': route_id},
    )
    log.info(
        'Route %d: Database updated with calculated_duration = %s days.',
        route_id,
        calculated_duration_in_days,
    )
