from types import SimpleNamespace

from eventyay.base.services import geo


def test_pinned_venue_uses_openstreetmap_coordinates():
    urls = geo.get_venue_external_map_urls(
        SimpleNamespace(location='Ignored address'),
        {'lat': 13.6989, 'lon': 100.5858},
    )

    assert urls == {
        'open_in_map_url': 'https://www.openstreetmap.org/?mlat=13.6989&mlon=100.5858#map=15/13.6989/100.5858',
        'directions_url': 'https://www.openstreetmap.org/directions?engine=fossgis_osrm_car&route=%3B13.6989,100.5858',
    }


def test_address_only_venue_searches_openstreetmap_address():
    urls = geo.get_venue_external_map_urls(
        SimpleNamespace(location={'en': 'Main St 1\nBerlin & Co'}),
        None,
    )

    assert urls is not None
    assert urls['open_in_map_url'] == 'https://www.openstreetmap.org/search?query=Main%20St%201,%20Berlin%20%26%20Co'
    assert urls['directions_url'] == 'https://www.openstreetmap.org/directions?engine=fossgis_osrm_car&route=%3BMain%20St%201,%20Berlin%20%26%20Co'


def test_venue_without_address_or_coordinates_returns_none():
    assert geo.get_venue_external_map_urls(SimpleNamespace(location=None), None) is None
