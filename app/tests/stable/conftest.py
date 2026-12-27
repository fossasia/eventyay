"""
Pytest fixtures for eventyay integration tests.
Provides test users, organizers, events, and authenticated clients.
"""
import pytest
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.dispatch import Signal
from django.utils import timezone

from eventyay.base import entitlements

User = get_user_model()


@pytest.fixture
def allow_all_entitlements(monkeypatch):
    """Ignore installed plan plugins so tests do not depend on the organizer's plan."""
    monkeypatch.setattr(entitlements, 'entitlement_check', Signal())


@pytest.fixture(scope='session')
def user_password_hash() -> str:
    return make_password('testpass123')


@pytest.fixture
def user(db, user_password_hash: str):
    """Create a regular test user."""
    return User.objects.create(
        email='testuser@example.com',
        password=user_password_hash,
        fullname='Test User',
        locale='en',
    )


@pytest.fixture(scope='session')
def staff_user_password_hash() -> str:
    return make_password('staffpass123')


@pytest.fixture
def staff_user(db, staff_user_password_hash: str):
    """Create a staff user with elevated permissions."""
    return User.objects.create(
        email='staff@example.com',
        password=staff_user_password_hash,
        fullname='Staff User',
        locale='en',
        is_staff=True,
    )


@pytest.fixture
def organizer(db):
    """Create a test organizer."""
    from eventyay.base.models import Organizer
    return Organizer.objects.create(
        name='Test Organizer',
        slug='testorg',
    )


@pytest.fixture
def event(db, organizer):
    """Create a test event with basic configuration."""
    from eventyay.base.models import Event
    now = timezone.now()
    return Event.objects.create(
        organizer=organizer,
        name='Test Event',
        slug='testevent',
        date_from=now + timedelta(days=30),
        date_to=now + timedelta(days=32),
        currency='USD',
        locale='en',
        is_public=True,
        live=True,
        email='test@example.com',
    )


@pytest.fixture
def room(db, event):
    """Create a test room for API throttling tests."""
    from django_scopes import scope

    from eventyay.base.models import Room

    with scope(event=event):
        return Room.objects.create(
            event=event,
            name='Test Room',
            description='A test room',
            position=1,
            capacity=50,
        )


@pytest.fixture
def team(db, organizer, user):
    """Create a team and add user as member."""
    from eventyay.base.models import Team
    team = Team.objects.create(
        organizer=organizer,
        name='Test Team',
        all_events=True,
        can_create_events=True,
        can_change_teams=True,
        can_manage_gift_cards=True,
        can_change_organizer_settings=True,
        can_change_event_settings=True,
        can_change_items=True,
        can_view_orders=True,
        can_change_orders=True,
        can_view_vouchers=True,
        can_change_vouchers=True,
    )
    team.members.add(user)
    return team


@pytest.fixture
def authenticated_client(client, user):
    """Return a client authenticated as regular user."""
    client.force_login(user)
    return client


@pytest.fixture
def staff_client(client, staff_user):
    """Return a client authenticated as staff user."""
    client.force_login(staff_user)
    return client


@pytest.fixture
def organizer_client(client, user, team):
    """Return a client authenticated as organizer team member."""
    client.force_login(user)
    return client
