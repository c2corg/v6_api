import datetime
from unittest import mock

from c2corg_api.models.partner_outing import PartnerOuting, PartnerRoute
from c2corg_api.scripts.jobs import fill_partner_routes


def test_fill_partner_routes_command(session, capsys):
    session.add(
        PartnerOuting(
            source='skitour',
            external_id='1',
            url='https://skitour.example/1',
            title='Pic Test',
            date=datetime.date(2026, 2, 14),
            activities=['skitouring'],
            routes=[{'id': '700', 'title': 'Pic Test, couloir N'}],
        )
    )
    session.commit()

    with (
        mock.patch.object(fill_partner_routes, 'setup_logging'),
        mock.patch.object(fill_partner_routes, 'get_appsettings', return_value={}),
        mock.patch.object(fill_partner_routes, 'engine_from_config'),
        mock.patch.object(fill_partner_routes, 'DBSession') as db_session,
        mock.patch.object(fill_partner_routes, 'Session') as make_session,
    ):
        db_session.get_bind.return_value = None
        make_session.return_value.__enter__.return_value = session
        assert fill_partner_routes.main(['fill', 'test.ini', '--batch', '1']) == 0

    assert '1 partner routes' in capsys.readouterr().out
    route = session.query(PartnerRoute).one()
    assert (route.source, route.external_id) == ('skitour', '700')
