"""The months of `best_periods` are stored in calendar order."""

from c2corg_api.schemas.waypoint import WaypointSchema


def test_best_periods_sorted_chronologically():
    # the months sent out of order are stored from January to December
    schema = WaypointSchema.model_validate(
        {
            'waypoint_type': 'climbing_outdoor',
            'best_periods': ['oct', 'jan', 'jun'],
        }
    )
    assert schema.best_periods == ['jan', 'jun', 'oct']
