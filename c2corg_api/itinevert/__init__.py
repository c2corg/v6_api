"""The search of the routes reachable by public transport (Itinevert).

A search starts from a transport hub of a town (a Navitia stop area), on a
class of days (the timetables repeat: kind of day x period). Two Navitia
`journeys` requests without destination / without origin give, for the whole
day, the earliest arrival at and the latest departure from every stop point
reachable; joined with the stop areas linked to the access waypoints, they
give the time on site of each waypoint and route.

The modules are plain functions, without database or Navitia calls, except
the ones of `search` which bind them together:
- `reachability`: the answers of Navitia reduced to the stop times, and the
  time on site of the waypoints and routes;
- `day_classes`: the class of days of a date;
- `hubs`: the transport hubs of a town.
"""
