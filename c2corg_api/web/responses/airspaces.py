"""The answer of the airspace tiles (web.airspaces, c2corg/c2c_ui#5359)."""

from c2corg_api.web.responses import RawAnswer

MEDIA_TYPE = 'application/vnd.mapbox-vector-tile'

AIRSPACE_TILE = RawAnswer(
    description=(
        'A Mapbox vector tile of one layer, `airspaces`: a polygon by airspace '
        '(data © openAIP, CC BY-NC 4.0: credit it where the layer is shown), '
        'with `openaip_id`, `name`, `type` (openAIP: 1 restricted, 2 danger, '
        '3 prohibited, 4 CTR, 7 TMA, 21 gliding sector, 28 aerial sporting '
        'or recreational activity, 34 LTA...), `icao_class` (0 A ... 6 G, '
        '8 SUA) '
        'and the limits `lower_value`, `lower_unit`, `lower_datum`, '
        '`upper_value`, `upper_unit`, `upper_datum` (unit 0 m, 1 ft, 6 FL; '
        'datum 0 GND, 1 MSL, 2 STD). Empty under zoom 5, none above zoom 12 '
        '(the map overzooms).'
    ),
    media_type=MEDIA_TYPE,
    schema={'type': 'string', 'format': 'binary'},
)
