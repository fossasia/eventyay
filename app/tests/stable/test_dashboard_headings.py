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
@pytest.mark.parametrize('kind', ['single', 'series', 'meetup'])
def test_dashboard_identifies_event_and_type(
    organizer_client, organizer, event, team, url_name, expected_heading, kind
):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    with scope(event=event):
        if kind == 'series':
            event.has_subevents = True
            event.save(update_fields=['has_subevents'])
            detail = 'Event series'
        elif kind == 'meetup':
            event.settings.set('event_type', 'meetup')
            detail = 'Meetup'
        else:
            detail = event.get_date_range_display()

    response = organizer_client.get(reverse(url_name, kwargs={'organizer': organizer.slug, 'event': event.slug}))
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    nav = soup.select_one('#event-nav')
    assert nav.select_one('h2').get_text(strip=True) == expected_heading
    assert nav.select_one('.dashboard-header-extra').get_text(strip=True) == f'{event.name} · {detail}'
    assert nav.select_one('.navigation-button') is not None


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
