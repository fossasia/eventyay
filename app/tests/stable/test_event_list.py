import re
from datetime import timedelta
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Event, EventMetaProperty, EventMetaValue, Organizer, Team, User


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('params', 'expected_names'),
    [
        ({}, ['Workshop', 'Test Event']),
        ({'ordering': 'date_from'}, ['Test Event', 'Workshop']),
        ({'meta_region': 'north'}, ['Test Event']),
        ({'meta_region': 'south'}, ['Workshop']),
        ({'meta_region': 'west'}, []),
    ],
)
def test_events_list_filters_without_loading_row_metadata(organizer_client, organizer, event, params, expected_names):
    region = EventMetaProperty.objects.create(organizer=organizer, name='region', default='north')
    workshop = Event.objects.create(
        organizer=organizer, name='Workshop', slug='workshop', date_from=event.date_from + timedelta(days=7), live=True
    )
    with scope(event=workshop):
        EventMetaValue.objects.create(event=workshop, property=region, value='south')

    with CaptureQueriesContext(connection) as queries:
        response = organizer_client.get(reverse('eventyay_common:events'), params)

    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    assert [link.get_text(strip=True) for link in soup.select('.event-name-col strong a')] == expected_names
    if not expected_names:
        assert 'No events found.' in soup.get_text()

    # The form reads team-scoped properties and checks values inside the event queries.
    for query in queries:
        sql = query['sql']
        if f'FROM "{EventMetaProperty._meta.db_table}"' in sql:
            assert f'FROM "{Team._meta.db_table}"' in sql
        if f'FROM "{EventMetaValue._meta.db_table}"' in sql:
            assert f'FROM "{Event._meta.db_table}"' in sql


@pytest.mark.django_db
def test_events_empty_state_when_search_has_no_match(client):
    with scopes_disabled():
        user = User.objects.create_user('testuser@eventyay.com', 'testpassword')
        orga = Organizer.objects.create(name='FOSSASIA', slug='fossasia')
        team = Team.objects.create(
            organizer=orga,
            name='Admin Team',
            all_events=True,
            can_create_events=True,
            can_change_event_settings=True,
        )
        team.members.add(user)
        now = timezone.now()
        Event.objects.create(
            organizer=orga,
            name='Open Tech Summit',
            slug='ots',
            date_from=now + timedelta(days=30),
            date_to=now + timedelta(days=32),
            currency='USD',
            locale='en',
            live=True,
        )
        Event.objects.create(
            organizer=orga,
            name='Draft Meetup',
            slug='draft-meetup',
            date_from=now + timedelta(days=40),
            date_to=now + timedelta(days=41),
            currency='USD',
            locale='en',
            live=False,
        )

    client.login(email='testuser@eventyay.com', password='testpassword')
    url = reverse('eventyay_common:events')

    # 1. Search with no matches
    response = client.get(url, {'query': 'nonexistent'})
    assert response.status_code == 200
    content = response.content.decode()
    assert 'No events found.' in content
    assert 'Open Tech Summit' not in content

    # 2. Search with matches
    response_match = client.get(url, {'query': 'Open Tech Summit'})
    assert response_match.status_code == 200
    content_match = response_match.content.decode()
    assert 'No events found.' not in content_match
    assert 'Open Tech Summit' in content_match

    # 3. The events page opens on the Live tab
    response_all = client.get(url)
    assert response_all.status_code == 200
    content_all = response_all.content.decode()
    assert 'No events found.' not in content_all
    assert 'Open Tech Summit' in content_all
    assert 'Draft Meetup' not in content_all
    assert re.search(r'<li role="presentation" class="active">\s*<a [^>]*>Live</a>', content_all)
    for label in ('Draft', 'Past', 'All'):
        assert not re.search(
            r'<li role="presentation" class="active">\s*<a [^>]*>' + label + r'</a>',
            content_all,
        )
    assert response_all.context['active_event_tab'] == 'live'
    assert 'fa-caret-right stats-arrow stats-arrow-collapsed' in content_all
    assert 'fa-caret-down stats-arrow stats-arrow-expanded' in content_all

    response_draft = client.get(url, {'tab': 'draft'})
    content_draft = response_draft.content.decode()
    assert response_draft.context['active_event_tab'] == 'draft'
    assert 'Draft Meetup' in content_draft
    assert 'Open Tech Summit' not in content_draft

    response_every = client.get(url, {'tab': 'all'})
    content_every = response_every.content.decode()
    assert response_every.context['active_event_tab'] == 'all'
    assert 'Open Tech Summit' in content_every
    assert 'Draft Meetup' in content_every

    response_conflict = client.get(url, {'tab': 'draft', 'status': 'live'})
    content_conflict = response_conflict.content.decode()
    assert response_conflict.context['active_event_tab'] == 'draft'
    assert 'Draft Meetup' in content_conflict
    assert 'Open Tech Summit' not in content_conflict

    response_blank_status = client.get(url, {'tab': 'live', 'status': ''})
    content_blank_status = response_blank_status.content.decode()
    assert response_blank_status.context['active_event_tab'] == 'live'
    assert 'Open Tech Summit' in content_blank_status
    assert 'Draft Meetup' not in content_blank_status

    response_unknown = client.get(url, {'status': 'unknown', 'query': 'Open Tech'})
    content_unknown = response_unknown.content.decode()
    assert response_unknown.context['active_event_tab'] == 'live'
    assert 'Open Tech Summit' in content_unknown
    assert 'Draft Meetup' not in content_unknown

    response_paged = client.get(url, {'tab': 'all', 'page': '1'})
    soup_paged = BeautifulSoup(response_paged.content, 'html.parser')
    tabs_ul = soup_paged.find('ul', class_='events-overview-tabs')
    assert tabs_ul is not None, 'events-overview-tabs <ul> not found in paged response'
    live_anchor = tabs_ul.find('a', string=re.compile(r'^\s*Live\s*$'))
    assert live_anchor is not None, 'Live tab <a> not found inside events-overview-tabs'
    live_href = live_anchor.get('href', '')
    assert 'page=' not in live_href, f'page= must not appear in Live tab href, got: {live_href!r}'


@pytest.mark.django_db
def test_events_empty_state_when_no_events_exist(client):
    with scopes_disabled():
        User.objects.create_user('emptyuser@eventyay.com', 'testpassword')

    client.login(email='emptyuser@eventyay.com', password='testpassword')
    url = reverse('eventyay_common:events')

    response = client.get(url)
    assert response.status_code == 200
    content = response.content.decode()
    assert 'No events yet' in content

    response_page = client.get(url, {'page_size': '50'})
    assert 'No events yet' in response_page.content.decode()

    response_tab = client.get(url, {'tab': 'past', 'status': 'past', 'page_size': '50'})
    tab_content = response_tab.content.decode()
    assert 'No events yet' not in tab_content
    assert 'No events found.' in tab_content


def _clone_url(event: Event) -> str:
    return reverse(
        'eventyay_common:event.clone',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )


@pytest.mark.django_db
def test_events_list_shows_clone_action_with_required_permissions(client):
    with scopes_disabled():
        user = User.objects.create_user('clone-ok@eventyay.com', 'testpassword')
        orga = Organizer.objects.create(name='Clone Org', slug='clone-org')
        now = timezone.now()
        live_event = Event.objects.create(
            organizer=orga,
            name='Live Cloneable',
            slug='live-cloneable',
            date_from=now + timedelta(days=10),
            date_to=now + timedelta(days=11),
            currency='USD',
            locale='en',
            live=True,
        )
        draft_event = Event.objects.create(
            organizer=orga,
            name='Draft Cloneable',
            slug='draft-cloneable',
            date_from=now + timedelta(days=20),
            date_to=now + timedelta(days=21),
            currency='USD',
            locale='en',
            live=False,
        )
        create_team = Team.objects.create(
            organizer=orga,
            name='Creators',
            all_events=False,
            can_create_events=True,
        )
        settings_team = Team.objects.create(
            organizer=orga,
            name='Event Editors',
            all_events=False,
            can_change_event_settings=True,
        )
        create_team.members.add(user)
        settings_team.members.add(user)
        settings_team.limit_events.add(live_event, draft_event)

    client.force_login(user)
    url = reverse('eventyay_common:events')

    live_response = client.get(url)
    assert live_response.status_code == 200
    live_soup = BeautifulSoup(live_response.content, 'html.parser')
    live_link = live_soup.find('a', href=_clone_url(live_event))
    assert live_link is not None
    assert live_link.get('title') == 'Clone event'
    assert live_link.get('data-toggle') == 'tooltip'
    assert live_link.select_one('span.fa.fa-copy') is not None

    draft_response = client.get(url, {'tab': 'draft'})
    assert draft_response.status_code == 200
    draft_soup = BeautifulSoup(draft_response.content, 'html.parser')
    assert draft_soup.find('a', href=_clone_url(draft_event)) is not None


@pytest.mark.django_db
def test_events_list_hides_clone_action_without_create_permission_for_organizer(client):
    with scopes_disabled():
        user = User.objects.create_user('multi-org@eventyay.com', 'testpassword')
        orga_allowed = Organizer.objects.create(name='Allowed Org', slug='allowed-org')
        orga_denied = Organizer.objects.create(name='Denied Org', slug='denied-org')
        now = timezone.now()
        event_allowed = Event.objects.create(
            organizer=orga_allowed,
            name='Allowed Event',
            slug='allowed-event',
            date_from=now + timedelta(days=10),
            date_to=now + timedelta(days=11),
            currency='USD',
            locale='en',
            live=True,
        )
        event_denied = Event.objects.create(
            organizer=orga_denied,
            name='Denied Event',
            slug='denied-event',
            date_from=now + timedelta(days=12),
            date_to=now + timedelta(days=13),
            currency='USD',
            locale='en',
            live=True,
        )
        team_allowed = Team.objects.create(
            organizer=orga_allowed,
            name='Allowed Team',
            all_events=True,
            can_create_events=True,
            can_change_event_settings=True,
        )
        team_denied = Team.objects.create(
            organizer=orga_denied,
            name='Denied Create Team',
            all_events=True,
            can_create_events=False,
            can_change_event_settings=True,
        )
        team_allowed.members.add(user)
        team_denied.members.add(user)

    client.force_login(user)
    response = client.get(reverse('eventyay_common:events'))
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    assert 'Allowed Event' in response.content.decode()
    assert 'Denied Event' in response.content.decode()
    assert soup.find('a', href=_clone_url(event_allowed)) is not None
    assert soup.find('a', href=_clone_url(event_denied)) is None


@pytest.mark.django_db
def test_events_list_hides_clone_action_without_event_settings_permission(client):
    with scopes_disabled():
        user = User.objects.create_user('no-settings@eventyay.com', 'testpassword')
        orga = Organizer.objects.create(name='No Settings Org', slug='no-settings-org')
        now = timezone.now()
        event = Event.objects.create(
            organizer=orga,
            name='Orders Only Event',
            slug='orders-only-event',
            date_from=now + timedelta(days=10),
            date_to=now + timedelta(days=11),
            currency='USD',
            locale='en',
            live=True,
        )
        team = Team.objects.create(
            organizer=orga,
            name='Orders Team',
            all_events=True,
            can_create_events=True,
            can_change_event_settings=False,
            can_view_orders=True,
        )
        team.members.add(user)

    client.force_login(user)
    response = client.get(reverse('eventyay_common:events'))
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    assert 'Orders Only Event' in response.content.decode()
    assert soup.find('a', href=_clone_url(event)) is None


@pytest.mark.django_db
def test_events_list_clone_action_respects_staff_session(client):
    with scopes_disabled():
        staff_user = User.objects.create_user('staff-clone@eventyay.com', 'testpassword', is_staff=True)
        orga = Organizer.objects.create(name='Staff Org', slug='staff-org')
        now = timezone.now()
        event = Event.objects.create(
            organizer=orga,
            name='Staff Visible Event',
            slug='staff-visible-event',
            date_from=now + timedelta(days=10),
            date_to=now + timedelta(days=11),
            currency='USD',
            locale='en',
            live=True,
        )
        team = Team.objects.create(
            organizer=orga,
            name='Readonly Team',
            all_events=True,
            can_create_events=False,
            can_change_event_settings=False,
            can_view_orders=True,
        )
        team.members.add(staff_user)

    client.force_login(staff_user)
    url = reverse('eventyay_common:events')

    inactive_response = client.get(url)
    assert inactive_response.status_code == 200
    inactive_soup = BeautifulSoup(inactive_response.content, 'html.parser')
    assert 'Staff Visible Event' in inactive_response.content.decode()
    assert inactive_soup.find('a', href=_clone_url(event)) is None

    with patch.object(User, 'has_active_staff_session', return_value=True):
        active_response = client.get(url)
    assert active_response.status_code == 200
    active_soup = BeautifulSoup(active_response.content, 'html.parser')
    assert active_soup.find('a', href=_clone_url(event)) is not None


@pytest.mark.django_db
def test_events_list_hides_clone_action_for_cross_organizer_limit_events(client):
    with scopes_disabled():
        user = User.objects.create_user('cross-limit@eventyay.com', 'testpassword')
        orga_a = Organizer.objects.create(name='Org A', slug='org-a')
        orga_b = Organizer.objects.create(name='Org B', slug='org-b')
        now = timezone.now()
        event_b = Event.objects.create(
            organizer=orga_b,
            name='Cross Limited Event',
            slug='cross-limited-event',
            date_from=now + timedelta(days=10),
            date_to=now + timedelta(days=11),
            currency='USD',
            locale='en',
            live=True,
        )
        team_a = Team.objects.create(
            organizer=orga_a,
            name='Foreign Settings Team',
            all_events=False,
            can_change_event_settings=True,
        )
        team_b = Team.objects.create(
            organizer=orga_b,
            name='Creator Only Team',
            all_events=True,
            can_create_events=True,
            can_change_event_settings=False,
        )
        team_a.members.add(user)
        team_a.limit_events.add(event_b)
        team_b.members.add(user)

    client.force_login(user)
    response = client.get(reverse('eventyay_common:events'))
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    assert 'Cross Limited Event' in response.content.decode()
    assert soup.find('a', href=_clone_url(event_b)) is None
