import re
import time

import pytest
from bs4 import BeautifulSoup
from django.contrib.postgres.operations import AddConstraintNotValid, ValidateConstraint
from django.contrib.staticfiles import finders
from django.db import connection, IntegrityError, transaction
from django.db.migrations.loader import MigrationLoader
from django.test import override_settings
from django.urls import reverse
from django_scopes import scope

from eventyay.base.meetup import EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE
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
def test_event_update_form_keeps_geo_zoom_when_field_is_not_submitted(event):
    event.geo_zoom = 7
    event.save(update_fields=['geo_zoom'])
    data = build_form_data(event)
    del data['geo_zoom']
    with scope(event=event):
        form = EventUpdateForm(data=data, instance=event, locales=['en'])
        assert form.is_valid(), form.errors
        form.save()
    event.refresh_from_db()
    assert event.geo_zoom == 7


@pytest.mark.django_db
def test_database_rejects_out_of_range_geo_zoom(event):
    with pytest.raises(IntegrityError), transaction.atomic():
        Event.objects.filter(pk=event.pk).update(geo_zoom=GEO_ZOOM_MAX + 1)


# Stylesheets that style the map boxes on the organizer settings, public and meetup pages.
MAP_PAGE_STYLESHEETS = (
    'pretixpresale/css/venue-map.css',
    'pretixpresale/css/meetup.css',
    'pretixcontrol/css/settings-mobile.css',
    'pretixcontrol/scss/_forms.scss',
)
MAP_BOX_SELECTOR = re.compile(r'\.(geo-map-frame|public-geodata-group|meetup-location-map|leaflet-container)\b')
SIZE_PROPERTY = re.compile(r'(?:^|[;{])\s*(width|max-width|min-width|height|max-height|min-height|aspect-ratio)\s*:')


def read_static_css(path: str) -> str:
    """Return a stylesheet without comments, with whitespace collapsed."""
    found = finders.find(path)
    assert found is not None, path
    with open(found, encoding='utf-8') as css_file:
        css = re.sub(r'/\*.*?\*/', '', css_file.read(), flags=re.DOTALL)
    return re.sub(r'\s+', ' ', css)


def test_shared_map_frame_dimensions():
    css = read_static_css('common/css/_geo_map.css')
    # The same box on every page at each screen width: 650 x 400 px from 1200 px,
    # 570 px wide below that, and the settings form width in a 4:5 box on phones.
    assert re.search(r'\.geo-map-frame \{[^}]*max-width: 650px;[^}]*aspect-ratio: 13 / 8;', css)
    assert re.search(r'@media \(max-width: 1199px\) \{ \.geo-map-frame \{ max-width: 570px; \} \}', css)
    assert re.search(
        r'@media \(max-width: 767px\) \{ \.geo-map-frame \{ '
        r'max-width: min\(650px, 100vw - 90px\); aspect-ratio: 4 / 5; \} \}',
        css,
    )


@pytest.mark.parametrize('path', MAP_PAGE_STYLESHEETS)
def test_page_stylesheets_do_not_override_map_size(path):
    # Any size set here would make one page's map differ from the shared box.
    css = read_static_css(path)
    violations = [
        f'{path}: "{selector.strip()}" sets {size.group(1)}'
        for selector, declarations in re.findall(r'([^{};]+)\{([^{}]*)\}', css)
        if MAP_BOX_SELECTOR.search(selector) and (size := SIZE_PROPERTY.search('{' + declarations))
    ]
    assert not violations, '; '.join(violations)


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


@pytest.mark.django_db
@override_settings(COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False)
def test_meetup_page_map_uses_shared_frame_and_saved_zoom(client, organizer, event):
    event.settings.set(EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE)
    event.location = 'Heidelberg, Germany'
    event.geo_lat = 49.39875
    event.geo_lon = 8.672434
    event.geo_zoom = 8
    event.save()
    response = client.get(f'/{organizer.slug}/{event.slug}/')
    assert response.status_code == 200
    doc = BeautifulSoup(response.content.decode(), 'html.parser')
    map_group = doc.select_one('.public-geodata-group.meetup-location-map')
    assert map_group is not None
    assert 'geo-map-frame' in map_group['class']
    assert map_group['data-zoom'] == '8'
    assert 'common/css/_geo_map.css' in str(doc.select_one('head'))


@pytest.mark.django_db
@override_settings(MIGRATION_MODULES={})
def test_geo_zoom_constraint_migration_uses_not_valid_and_separate_validation():
    loader = MigrationLoader(connection, ignore_no_migrations=True)
    migration = loader.get_migration('base', '0115_event_geo_zoom')

    assert migration.atomic is False
    assert ('base', '0114_shorttoken_kiosk_token_id') in migration.dependencies
    assert len(migration.operations) == 3

    add_ops = [
        (idx, op) for idx, op in enumerate(migration.operations) if isinstance(op, AddConstraintNotValid)
    ]
    validate_ops = [
        (idx, op) for idx, op in enumerate(migration.operations) if isinstance(op, ValidateConstraint)
    ]
    assert len(add_ops) == 1
    assert len(validate_ops) == 1

    add_idx, add_op = add_ops[0]
    validate_idx, validate_op = validate_ops[0]
    assert add_op.constraint.name == 'event_geo_zoom_lte_max'
    assert validate_op.name == 'event_geo_zoom_lte_max'
    assert add_idx < validate_idx

    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT convalidated
            FROM pg_constraint
            WHERE conrelid = 'base_event'::regclass
              AND conname = 'event_geo_zoom_lte_max'
            """
        )
        row = cursor.fetchone()
    assert row == (True,)
