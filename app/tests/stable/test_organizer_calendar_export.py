from datetime import timedelta
from urllib.parse import parse_qs, unquote_plus, urlparse

import pytest
from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import Event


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


def feed_query(location):
    parsed = urlparse(location)
    if 'cid' in parse_qs(parsed.query):
        cid = parse_qs(parsed.query)['cid'][0]
        return parse_qs(urlparse(cid).query)
    return parse_qs(parsed.query)


@pytest.mark.django_db
def test_calendar_redirect_keeps_locale_and_metadata_filters(client, organizer, event):
    response = client.get(
        f'/{organizer.slug}/events/export/google-calendar/'
        '?locale=de&attr[track]=A&style=week&year=2026&month=12&old=1&page=2',
        follow=False,
    )
    assert response.status_code == 302
    query = feed_query(response['Location'])
    assert query['locale'] == ['de']
    assert query['attr[track]'] == ['A']
    assert 'style' not in query
    assert 'year' not in query
    assert 'month' not in query
    assert 'old' not in query
    assert 'page' not in query


def publish_event(event):
    with scope(event=event):
        event.is_public = True
        event.live = True
        event.save()


@pytest.mark.django_db
def test_organizer_views_show_add_to_calendar_and_event_rows(client, organizer, event):
    publish_event(event)
    now = timezone.now()
    past_event = Event.objects.create(
        organizer=organizer,
        name='Past Event',
        slug='pastevent',
        date_from=now - timedelta(days=30),
        date_to=now - timedelta(days=28),
        currency='USD',
        locale='en',
        is_public=True,
        live=True,
        email='test@example.com',
    )
    base = f'/{organizer.slug}/'
    upcoming = client.get(base)
    assert upcoming.status_code == 200
    html = upcoming.content.decode()
    assert 'Add to Calendar' in html
    assert 'google-calendar' in html
    assert 'webcal' in html
    assert 'events/ical/' in html
    assert 'Upcoming events' in html
    assert '>Event<' in html
    assert '>Date<' in html
    assert 'More info' not in html
    assert 'Status' not in html
    assert 'organizer-event-list-logo' in html
    assert 'organizer-event-list-name' in html
    assert '<img' not in html.split('organizer-event-list-logo', 1)[1].split('</div>', 1)[0]

    past = client.get(f'{base}?old=1')
    assert past.status_code == 200
    past_html = past.content.decode()
    assert 'Past events' in past_html
    assert 'Add to Calendar' in past_html
    assert past_event.name in past_html
    assert 'organizer-event-list-logo' in past_html

    for style in ('week', 'calendar'):
        view = client.get(f'{base}?style={style}')
        assert view.status_code == 200
        page = view.content.decode()
        assert 'Add to Calendar' in page
        assert 'google-calendar' in page
        assert 'webcal' in page
        assert 'events/ical/' in page


@pytest.mark.django_db
def test_organizer_event_row_shows_logo(client, organizer, event):
    publish_event(event)
    with scope(event=event):
        event.settings.event_logo_image = 'https://cdn.example.com/event-logo.png'
        event.save()
    response = client.get(f'/{organizer.slug}/')
    assert response.status_code == 200
    html = response.content.decode()
    logo_html = html.split('organizer-event-list-logo', 1)[1].split('</div>', 1)[0]
    assert 'https://cdn.example.com/event-logo.png' in logo_html


@pytest.mark.django_db
def test_organizer_feed_links_preserve_persisted_session_filters(client, organizer, event):
    publish_event(event)
    client.get(f'/{organizer.slug}/?attr[track]=A&attr_persist=1')
    week_view = client.get(f'/{organizer.slug}/?style=week')
    assert week_view.status_code == 200
    page = week_view.content.decode()
    assert 'attr%5Btrack%5D=A' in page

    client.get(f'/{organizer.slug}/?attr[track]=B&attr_persist=1')
    redirect_resp = client.get(
        f'/{organizer.slug}/events/export/google-calendar/?attr[track]=A&locale=en',
        follow=False,
    )
    assert redirect_resp.status_code == 302
    assert feed_query(redirect_resp['Location'])['attr[track]'] == ['A']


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
    json_response = client.get(f'/{organizer.slug}/events/export/schedule.json/')
    assert json_response.status_code == 200
