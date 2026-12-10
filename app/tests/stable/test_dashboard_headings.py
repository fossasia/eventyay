import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.urls import reverse
from django_scopes import scope


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize(
    ('url_name', 'expected_heading'),
    [
        ('eventyay_common:event.index', 'Event dashboard'),
        ('control:event.index', 'Tickets dashboard'),
        ('orga:event.dashboard', 'Talks dashboard'),
    ],
)
def test_dashboard_headings_display_title_and_event_subtitle(
    organizer_client, organizer, event, team, url_name, expected_heading
):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    with scope(event=event):
        expected_date = event.get_date_range_display()

    response = organizer_client.get(reverse(url_name, kwargs={'organizer': organizer.slug, 'event': event.slug}))

    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    nav_title = soup.select_one('#event-nav .navigation-title')
    assert nav_title is not None
    heading = nav_title.select_one('h2.dashboard-header-title')
    subtitle = nav_title.select_one('.dashboard-header-extra')
    assert heading is not None
    assert heading.get_text(strip=True) == expected_heading
    assert subtitle is not None
    assert subtitle.get_text(strip=True) == f'{event.name} · {expected_date}'
    assert soup.select_one('#event-nav .navigation-button') is not None


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize(
    ('url_name', 'expected_heading'),
    [
        ('eventyay_common:event.index', 'Event dashboard'),
        ('control:event.index', 'Tickets dashboard'),
    ],
)
def test_event_series_dashboards_display_series_subtitle(
    organizer_client, organizer, event, url_name, expected_heading
):
    event.has_subevents = True
    event.save(update_fields=['has_subevents'])

    response = organizer_client.get(reverse(url_name, kwargs={'organizer': organizer.slug, 'event': event.slug}))

    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    heading = soup.select_one('#event-nav .navigation-title h2.dashboard-header-title')
    subtitle = soup.select_one('#event-nav .navigation-title .dashboard-header-extra')
    assert heading is not None
    assert heading.get_text(strip=True) == expected_heading
    assert subtitle is not None
    assert subtitle.get_text(strip=True) == f'{event.name} · Event series'


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize(
    ('url_name', 'expected_heading'),
    [
        ('control:event.index', 'Tickets dashboard'),
        ('orga:event.dashboard', 'Talks dashboard'),
    ],
)
def test_meetup_dashboards_display_meetup_subtitle(
    organizer_client, organizer, event, team, url_name, expected_heading
):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    event.settings.set('event_type', 'meetup')

    response = organizer_client.get(reverse(url_name, kwargs={'organizer': organizer.slug, 'event': event.slug}))

    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    heading = soup.select_one('#event-nav .navigation-title h2.dashboard-header-title')
    subtitle = soup.select_one('#event-nav .navigation-title .dashboard-header-extra')
    assert heading is not None
    assert heading.get_text(strip=True) == expected_heading
    assert subtitle is not None
    assert subtitle.get_text(strip=True) == f'{event.name} · Meetup'
