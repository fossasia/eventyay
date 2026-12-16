import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.urls import reverse
from django_scopes import scope
from i18nfield.strings import LazyI18nString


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
        ('orga:event.dashboard', 'Talks dashboard'),
    ],
)
def test_event_series_dashboards_display_series_subtitle(
    organizer_client, organizer, event, team, url_name, expected_heading
):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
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
        ('eventyay_common:event.index', 'Event dashboard'),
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


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_non_dashboard_header_nav_keeps_plain_heading(organizer_client, organizer, event):
    response = organizer_client.get(
        reverse('control:event.orders', kwargs={'organizer': organizer.slug, 'event': event.slug})
    )

    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    nav_title = soup.select_one('#event-nav .navigation-title')
    assert nav_title is not None
    assert nav_title.select_one('h2') is not None
    assert nav_title.select_one('h2.dashboard-header-title') is None
    assert nav_title.select_one('.dashboard-header-extra') is None


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize(
    'url_name',
    [
        'eventyay_common:event.index',
        'control:event.index',
        'orga:event.dashboard',
    ],
)
def test_dashboard_headings_localize_event_name(organizer_client, organizer, event, team, user, url_name):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    user.locale = 'de'
    user.save(update_fields=['locale'])
    event.settings.set('locales', ['en', 'de'])
    event.settings.set('locale', 'de')
    event.name = LazyI18nString({'en': 'English Summit', 'de': 'Deutscher Gipfel'})
    event.save(update_fields=['name'])

    response = organizer_client.get(reverse(url_name, kwargs={'organizer': organizer.slug, 'event': event.slug}))

    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    subtitle = soup.select_one('#event-nav .navigation-title .dashboard-header-extra')
    assert subtitle is not None
    assert subtitle.get_text(strip=True).startswith('Deutscher Gipfel · ')
