from unittest.mock import MagicMock

import pytest
from django.contrib.auth.models import AnonymousUser

from eventyay.base.meetup import MEETUP_EVENT_TYPE
from eventyay.base.models import Team
from eventyay.eventyay_common.permissions import (
    user_has_talk_dashboard_access,
    user_has_ticket_dashboard_access,
    user_has_video_dashboard_access,
)
from eventyay.eventyay_common.utils import EventCreatedFor
from eventyay.multidomain.views import (
    build_video_module_nav,
    is_talk_event_created_for_nav,
    safe_reverse,
)


@pytest.fixture
def rf_request(rf):
    request = rf.get('/video/event/testorg/testevent/')
    request.session = MagicMock(session_key='sess-1')
    return request


@pytest.fixture
def talk_only_team(db, organizer, event, user):
    team = Team.objects.create(
        organizer=organizer,
        name='Talk only',
        all_events=False,
        can_change_submissions=True,
    )
    team.limit_events.add(event)
    team.members.add(user)
    return team


@pytest.fixture
def video_only_team(db, organizer, event, user):
    team = Team.objects.create(
        organizer=organizer,
        name='Video only',
        all_events=False,
        can_video_manage_content=True,
    )
    team.limit_events.add(event)
    team.members.add(user)
    return team


@pytest.fixture
def reviewer_team(db, organizer, event, user):
    team = Team.objects.create(
        organizer=organizer,
        name='Reviewers',
        all_events=False,
        is_reviewer=True,
    )
    team.limit_events.add(event)
    team.members.add(user)
    return team


@pytest.fixture
def checkin_team(db, organizer, event, user):
    team = Team.objects.create(
        organizer=organizer,
        name='Check-in',
        all_events=False,
        can_checkin_orders=True,
    )
    team.limit_events.add(event)
    team.members.add(user)
    return team


@pytest.fixture
def ticket_only_team(db, organizer, event, user):
    team = Team.objects.create(
        organizer=organizer,
        name='Ticket orders',
        all_events=False,
        can_view_orders=True,
    )
    team.limit_events.add(event)
    team.members.add(user)
    return team


def _expect_nav(request, event, user, expected):
    request.user = user
    nav = build_video_module_nav(request, event)
    assert nav == expected


@pytest.mark.django_db
def test_module_nav_ticket_team_matches_ticket_dashboard_access(user, organizer, event, ticket_only_team, rf_request):
    _expect_nav(
        rf_request,
        event,
        user,
        {
            'home': True,
            'tickets': user_has_ticket_dashboard_access(user, organizer, event),
            'talks': False,
            'videos': user_has_video_dashboard_access(user, organizer, event),
        },
    )


@pytest.mark.django_db
def test_module_nav_talk_only_team(user, organizer, event, talk_only_team, rf_request):
    _expect_nav(
        rf_request,
        event,
        user,
        {
            'home': True,
            'tickets': False,
            'talks': user_has_talk_dashboard_access(user, organizer, event)
            and is_talk_event_created_for_nav(event),
            'videos': False,
        },
    )


@pytest.mark.django_db
def test_module_nav_reviewer_team(user, organizer, event, reviewer_team, rf_request):
    _expect_nav(
        rf_request,
        event,
        user,
        {
            'home': True,
            'tickets': False,
            'talks': user_has_talk_dashboard_access(user, organizer, event)
            and is_talk_event_created_for_nav(event),
            'videos': False,
        },
    )


@pytest.mark.django_db
def test_module_nav_checkin_team_has_ticket_access(user, organizer, event, checkin_team, rf_request):
    assert user_has_ticket_dashboard_access(user, organizer, event) is True
    _expect_nav(
        rf_request,
        event,
        user,
        {'home': True, 'tickets': True, 'talks': False, 'videos': False},
    )


@pytest.mark.django_db
def test_module_nav_video_only_team(user, organizer, event, video_only_team, rf_request):
    _expect_nav(
        rf_request,
        event,
        user,
        {
            'home': True,
            'tickets': False,
            'talks': False,
            'videos': user_has_video_dashboard_access(user, organizer, event),
        },
    )


@pytest.mark.django_db
def test_module_nav_staff_without_active_session(db, organizer, event, rf_request):
    from eventyay.base.models import User

    staff = User.objects.create_user(email='staff-nav@example.com', password='pw')
    staff.is_staff = True
    staff.save()
    rf_request.user = staff
    nav = build_video_module_nav(rf_request, event)
    assert nav == {'home': True, 'tickets': False, 'talks': False, 'videos': False}


@pytest.mark.django_db
def test_module_nav_meetup_hides_home_tickets_talks(user, organizer, event, ticket_only_team, rf_request):
    event.settings.set('event_type', MEETUP_EVENT_TYPE)
    _expect_nav(
        rf_request,
        event,
        user,
        {
            'home': False,
            'tickets': False,
            'talks': False,
            'videos': user_has_video_dashboard_access(user, organizer, event),
        },
    )


@pytest.mark.django_db
def test_module_nav_hides_talks_when_talk_not_created(user, organizer, event, talk_only_team, rf_request):
    event.settings.set('create_for', EventCreatedFor.TICKET.value)
    assert is_talk_event_created_for_nav(event) is False
    _expect_nav(
        rf_request,
        event,
        user,
        {'home': True, 'tickets': False, 'talks': False, 'videos': False},
    )


@pytest.mark.django_db
def test_module_nav_ticket_and_talk_urls_follow_visibility_flags(user, organizer, event, ticket_only_team, rf_request):
    rf_request.user = user
    nav = build_video_module_nav(rf_request, event)
    ticket_url = (
        safe_reverse('control:event.index', organizer=organizer.slug, event=event.slug)
        if nav['tickets']
        else None
    )
    talk_url = (
        safe_reverse('orga:event.dashboard', organizer=organizer.slug, event=event.slug)
        if nav['talks']
        else None
    )
    assert (ticket_url is not None) == nav['tickets']
    assert (talk_url is not None) == nav['talks']


@pytest.mark.django_db
def test_module_nav_anonymous_user(rf_request, event):
    rf_request.user = AnonymousUser()
    assert build_video_module_nav(rf_request, event) == {
        'home': True,
        'tickets': False,
        'talks': False,
        'videos': False,
    }