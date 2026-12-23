from urllib.parse import parse_qs, urlsplit

import pytest

from eventyay.base.services.geo import build_venue_map_links


def test_links_use_coordinates_when_known():
    links = build_venue_map_links({'lat': 13.6852, 'lon': 100.6097}, 'True Digital Park West, Bangkok')

    view = urlsplit(links['view'])
    assert view.netloc == 'www.openstreetmap.org'
    assert parse_qs(view.query) == {'mlat': ['13.6852'], 'mlon': ['100.6097']}
    assert view.fragment == 'map=17/13.6852/100.6097'

    directions = urlsplit(links['directions'])
    assert directions.path == '/directions'
    assert parse_qs(directions.query) == {'route': [';13.6852,100.6097']}


def test_links_fall_back_to_address_search():
    links = build_venue_map_links(None, 'Main Hall\nExample Street 1 & 2 #3\nBerlin')

    view = urlsplit(links['view'])
    assert view.path == '/search'
    query = parse_qs(view.query)['query'][0]
    assert 'Example Street 1 & 2 #3' in query
    assert '\n' not in query
    assert view.fragment == ''

    directions = urlsplit(links['directions'])
    assert directions.path == '/directions'
    assert parse_qs(directions.query)['to'] == [query]


@pytest.mark.parametrize('address', [None, '', '   \n  '])
def test_no_links_without_coordinates_or_address(address):
    assert build_venue_map_links(None, address) is None
