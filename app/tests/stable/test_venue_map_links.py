from urllib.parse import parse_qs, urlsplit

import pytest

from eventyay.base.meetup import EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE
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
    assert query == 'Main Hall, Example Street 1 & 2 #3, Berlin'
    assert view.fragment == ''

    directions = urlsplit(links['directions'])
    assert directions.path == '/directions'
    assert parse_qs(directions.query)['to'] == [query]


@pytest.mark.parametrize('address', [None, '', '   \n  '])
def test_no_links_without_coordinates_or_address(address):
    assert build_venue_map_links(None, address) is None


@pytest.mark.django_db
def test_event_page_shows_directions_for_coordinates_without_address(client, organizer, event):
    event.location = None
    event.geo_lat = 13.6852
    event.geo_lon = 100.6097
    event.save()

    response = client.get(f'/{organizer.slug}/{event.slug}/')

    assert response.status_code == 200
    content = response.content.decode()
    assert 'https://www.openstreetmap.org/directions?route=%3B13.6852%2C100.6097' in content
    assert 'venue-copy-address' not in content
    assert 'data-address=""' in content


@pytest.mark.django_db
def test_meetup_page_explains_an_address_without_a_pin(client, organizer, event):
    event.settings.set(EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE)
    event.location = 'Main Hall\nBerlin'
    event.geo_lat = None
    event.geo_lon = None
    event.save()

    response = client.get(f'/{organizer.slug}/{event.slug}/')

    assert response.status_code == 200
    content = response.content.decode()
    assert 'meetup-location-address' in content
    assert 'venue-map-unavailable' in content
    assert 'https://www.openstreetmap.org/search?query=Main+Hall%2C+Berlin' in content


@pytest.mark.django_db
@pytest.mark.parametrize(('coordinates', 'link_count'), [((13.6852, 100.6097), 1), ((None, None), 2)])
def test_event_page_links_the_card_address_only_without_a_map(client, organizer, event, coordinates, link_count):
    event.location = 'Main Hall\nBerlin'
    event.geo_lat, event.geo_lon = coordinates
    event.save()

    response = client.get(f'/{organizer.slug}/{event.slug}/')

    assert response.status_code == 200
    # The address under the event title is always a link.
    assert response.content.decode().count("class='venue-address-link'") == link_count
