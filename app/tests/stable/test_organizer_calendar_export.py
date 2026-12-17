from urllib.parse import unquote_plus

import pytest
from django_scopes import scope


@pytest.mark.django_db
def test_organizer_google_calendar_redirect_uses_http_cid(client, organizer, event, settings):
    settings.SITE_URL = 'https://eventyay.example.com'
    with scope(event=event):
        event.is_public = True
        event.live = True
        event.save()
    response = client.get(f'/{organizer.slug}/events/export/google-calendar/', follow=False)
    assert response.status_code == 302
    location = unquote_plus(response['Location'])
    assert 'calendar.google.com/calendar/r?' in location
    assert 'cid=http://' in location
    assert 'https://eventyay.example.com' not in location
    assert 'events/ical' in location


@pytest.mark.django_db
def test_organizer_ical_includes_event_url_and_name(client, organizer, event):
    with scope(event=event):
        event.is_public = True
        event.live = True
        event.save()
    response = client.get(f'/{organizer.slug}/events/ical/?locale=en')
    assert response.status_code == 200
    content = response.content.decode()
    assert 'Test Event' in content
    assert 'URL:' in content
    assert organizer.slug in content
    assert event.slug in content


@pytest.mark.django_db
def test_organizer_ical_handles_missing_timezone(client, organizer, event):
    with scope(event=event):
        event.is_public = True
        event.live = True
        event.settings.timezone = ''
        event.save()
    response = client.get(f'/{organizer.slug}/events/ical/?locale=en')
    assert response.status_code == 200
    assert b'BEGIN:VCALENDAR' in response.content