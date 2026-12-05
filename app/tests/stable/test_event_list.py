import re
from datetime import timedelta

import pytest
from bs4 import BeautifulSoup
from django.urls import reverse
from django.utils import timezone
from django_scopes import scopes_disabled

from eventyay.base.models import Event, Organizer, Team, User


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

@pytest.mark.django_db
@pytest.mark.parametrize(
    ('can_create_events', 'can_change_event_settings', 'clone_visible'),
    [
        (True, True, True),
        (False, True, False),
        (True, False, False),
    ],
)
def test_clone_event_action_requires_both_permissions(
    client, can_create_events, can_change_event_settings, clone_visible
):
    with scopes_disabled():
        user = User.objects.create_user('cloneuser@eventyay.com', 'testpassword')
        organizer = Organizer.objects.create(name='FOSSASIA', slug='clone-test')
        team = Team.objects.create(
            organizer=organizer,
            name='Test Team',
            all_events=True,
            can_create_events=can_create_events,
            can_change_event_settings=can_change_event_settings,
        )
        team.members.add(user)

        now = timezone.now()
        event = Event.objects.create(
            organizer=organizer,
            name='Clone Test Event',
            slug='clone-test-event',
            date_from=now + timedelta(days=30),
            date_to=now + timedelta(days=32),
            currency='USD',
            locale='en',
            live=True,
        )

    client.login(email='cloneuser@eventyay.com', password='testpassword')
    response = client.get(reverse('eventyay_common:events'))

    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    clone_link = soup.find('a', title='Clone event')

    assert (clone_link is not None) == clone_visible

    if clone_visible:
        assert clone_link['href'] == reverse(
            'eventyay_common:event.clone',
            kwargs={'organizer': organizer.slug, 'event': event.slug},
        )

@pytest.mark.django_db
def test_clone_event_action_with_permissions_from_separate_teams(client):
    with scopes_disabled():
        user = User.objects.create_user(
            'separate-teams@eventyay.com', 'testpassword'
        )
        organizer = Organizer.objects.create(
            name='FOSSASIA', slug='separate-teams'
        )

        create_team = Team.objects.create(
            organizer=organizer,
            name='Event Creators',
            all_events=True,
            can_create_events=True,
        )
        settings_team = Team.objects.create(
            organizer=organizer,
            name='Event Settings',
            all_events=True,
            can_change_event_settings=True,
        )
        create_team.members.add(user)
        settings_team.members.add(user)

        event = Event.objects.create(
            organizer=organizer,
            name='Separate Teams Event',
            slug='separate-teams-event',
            date_from=timezone.now() + timedelta(days=30),
            date_to=timezone.now() + timedelta(days=32),
            currency='USD',
            locale='en',
            live=True,
        )

    client.login(email='separate-teams@eventyay.com', password='testpassword')
    response = client.get(reverse('eventyay_common:events'))

    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    clone_link = soup.find('a', title='Clone event')

    assert clone_link is not None
    assert clone_link['href'] == reverse(
        'eventyay_common:event.clone',
        kwargs={'organizer': organizer.slug, 'event': event.slug},
    )
    assert clone_link['aria-label'] == 'Clone event'
    assert clone_link.find('span')['aria-hidden'] == 'true'

