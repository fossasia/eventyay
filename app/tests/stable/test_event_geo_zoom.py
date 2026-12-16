import time

import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import Event
from eventyay.consts import GEO_ZOOM_DEFAULT, GEO_ZOOM_MAX
from eventyay.eventyay_common.forms.event import EventUpdateForm


def build_form_data(event: Event, **overrides: str) -> dict[str, str]:
    data = {
        'name_0': 'Test Event',
        'slug': event.slug,
        'date_from_0': f'{event.date_from:%Y-%m-%d}',
        'date_from_1': f'{event.date_from:%H:%M:%S}',
        'date_to_0': f'{event.date_to:%Y-%m-%d}',
        'date_to_1': f'{event.date_to:%H:%M:%S}',
        'location_0': 'Heidelberg, Germany',
        'geo_lat': '49.398750',
        'geo_lon': '8.672434',
        'geo_zoom': '11',
    }
    data.update(overrides)
    return data


def bind_form(event: Event, **overrides: str) -> EventUpdateForm:
    return EventUpdateForm(
        data=build_form_data(event, **overrides),
        instance=event,
        locales=['en'],
    )


@pytest.mark.django_db
def test_event_update_form_stores_geo_zoom(event):
    with scope(event=event):
        form = bind_form(event)
        assert form.is_valid(), form.errors
        form.save()
    event.refresh_from_db()
    assert event.geo_zoom == 11


@pytest.mark.django_db
def test_event_update_form_keeps_geo_zoom_empty_when_not_set(event):
    with scope(event=event):
        form = bind_form(event, geo_zoom='')
        assert form.is_valid(), form.errors
        form.save()
    event.refresh_from_db()
    assert event.geo_zoom is None


@pytest.mark.django_db
def test_event_update_form_rejects_out_of_range_geo_zoom(event):
    with scope(event=event):
        form = bind_form(event, geo_zoom=str(GEO_ZOOM_MAX + 1))
        assert not form.is_valid()
    assert 'geo_zoom' in form.errors


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver', COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False)
def test_settings_page_renders_saved_geo_zoom(organizer_client, organizer, event):
    event.geo_zoom = 9
    event.save(update_fields=['geo_zoom'])
    # Skip the re-authentication redirect for event settings.
    session = organizer_client.session
    session['eventyay_auth_login_time'] = int(time.time())
    session.save()
    url = reverse(
        'eventyay_common:event.update',
        kwargs={'organizer': organizer.slug, 'event': event.slug},
    )
    response = organizer_client.get(url)
    assert response.status_code == 200
    doc = BeautifulSoup(response.content.decode(), 'html.parser')
    zoom_input = doc.select_one('.geodata-group input[name="geo_zoom"]')
    assert zoom_input is not None
    assert zoom_input['type'] == 'hidden'
    assert zoom_input['value'] == '9'
    assert 'common/css/_geo_map.css' in str(doc.select_one('head'))


@pytest.mark.django_db
@override_settings(COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False)
@pytest.mark.parametrize(('geo_zoom', 'expected'), [(6, '6'), (None, str(GEO_ZOOM_DEFAULT))])
def test_public_page_map_uses_saved_geo_zoom(client, organizer, event, geo_zoom, expected):
    event.location = 'Heidelberg, Germany'
    event.geo_lat = 49.39875
    event.geo_lon = 8.672434
    event.geo_zoom = geo_zoom
    event.save()
    response = client.get(f'/{organizer.slug}/{event.slug}/')
    assert response.status_code == 200
    doc = BeautifulSoup(response.content.decode(), 'html.parser')
    map_group = doc.select_one('.public-geodata-group')
    assert map_group is not None
    assert 'geo-map-frame' in map_group['class']
    # Events without a saved zoom keep the previous default.
    assert map_group['data-zoom'] == expected
    # Visitors interact with the map, so it must not be hidden from assistive technology.
    map_target = map_group.select_one('.public-geodata-map')
    assert not map_target.has_attr('aria-hidden')
    assert map_target['aria-label']
