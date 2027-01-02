"""Tests for the role-aware common user dashboard (#5141)."""

from datetime import timedelta
from decimal import Decimal

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.urls import reverse
from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import Event, Order, Organizer, Submission, SubmissionType, Team
from eventyay.base.models.submission import SubmissionStates


User = get_user_model()

pytestmark = pytest.mark.django_db


def _create_user(email: str, *, fullname: str = 'Ada Lovelace', verified: bool = True) -> User:
    user = User.objects.create_user(
        email=email,
        password='testpass123',
        locale='en',
        fullname=fullname,
    )
    if verified:
        EmailAddress.objects.create(user=user, email=email, verified=True, primary=True)
    return user


def _create_event(organizer: Organizer, slug: str, name: str, *, days_offset: int, live: bool = True) -> Event:
    start = timezone.now() + timedelta(days=days_offset)
    return Event.objects.create(
        organizer=organizer,
        name=name,
        slug=slug,
        date_from=start,
        date_to=start + timedelta(days=2),
        currency='EUR',
        locale='en',
        is_public=True,
        live=live,
        testmode=False,
        email='org@example.com',
    )


def _create_order(
    event: Event,
    email: str,
    *,
    code: str,
    status: str = Order.STATUS_PAID,
    require_approval: bool = False,
) -> Order:
    with scope(event=event):
        return Order.objects.create(
            event=event,
            code=code,
            status=status,
            require_approval=require_approval,
            email=email,
            total=Decimal('25.00'),
            datetime=timezone.now(),
            expires=timezone.now() + timedelta(days=7),
            locale='en',
        )


def _create_submission(
    event: Event,
    speaker: User,
    *,
    title: str,
    state: str = SubmissionStates.CONFIRMED,
) -> Submission:
    with scope(event=event):
        sub_type, _created = SubmissionType.objects.get_or_create(
            event=event,
            name='Talk',
            defaults={'default_duration': 30},
        )
        submission = Submission.objects.create(
            event=event,
            title=title,
            submission_type=sub_type,
            state=state,
        )
        submission.speakers.add(speaker)
        return submission


def test_new_user_gets_onboarding_dashboard(client):
    user = _create_user('brandnew@example.com', fullname='')
    client.force_login(user)

    response = client.get(reverse('eventyay_common:dashboard'))
    assert response.status_code == 200
    html = response.content.decode()
    assert 'Welcome to Eventyay!' in html
    assert 'Next up' not in html
    assert 'Needs your attention' not in html
    assert 'My tickets' not in html
    assert 'My sessions & proposals' not in html


def test_attendee_dashboard_shows_next_up_tickets_and_pending_payment(client):
    organizer = Organizer.objects.create(name='Summit Org', slug='summit-org')
    upcoming = _create_event(organizer, 'conf-2027', 'Open Source Conf', days_offset=10)
    later = _create_event(organizer, 'later-2027', 'Later Conf', days_offset=40)
    attendee = _create_user('attendee@example.com')

    _create_order(upcoming, attendee.email, code='PAY01', status=Order.STATUS_PENDING, require_approval=False)
    _create_order(later, attendee.email, code='CANC1', status=Order.STATUS_CANCELED)
    _create_order(later, attendee.email, code='EXP01', status=Order.STATUS_EXPIRED)

    client.force_login(attendee)
    response = client.get(reverse('eventyay_common:dashboard'))
    assert response.status_code == 200
    html = response.content.decode()

    assert 'Next up' in html
    assert 'Open Source Conf' in html
    assert 'Needs your attention' in html
    assert 'Payment pending' in html
    assert 'Complete payment' in html
    assert 'My tickets' in html
    assert 'PAY01' in html
    assert 'CANC1' in html
    assert 'Canceled' in html
    assert 'Expired' in html
    # Permission isolation: attendee without organiser teams never sees organiser controls.
    assert 'Organising' not in html
    assert 'Create event' not in html
    assert 'My sessions & proposals' not in html


def test_unverified_email_cannot_view_another_users_orders(client):
    organizer = Organizer.objects.create(name='IDOR Org', slug='idor-org')
    upcoming = _create_event(organizer, 'idor-conf', 'Private Order Conf', days_offset=12)
    _create_order(upcoming, 'victim@example.com', code='SECRET99', status=Order.STATUS_PAID)

    unverified_user = _create_user('victim@example.com', verified=False)
    EmailAddress.objects.create(
        user=unverified_user,
        email='victim@example.com',
        verified=False,
        primary=True,
    )
    client.force_login(unverified_user)

    dash_response = client.get(reverse('eventyay_common:dashboard'))
    assert dash_response.status_code == 200
    dash_html = dash_response.content.decode()
    assert 'SECRET99' not in dash_html
    assert 'My tickets' not in dash_html
    assert 'Welcome to Eventyay!' in dash_html

    orders_response = client.get(reverse('eventyay_common:orders'))
    assert orders_response.status_code == 200
    assert 'SECRET99' not in orders_response.content.decode()


def test_speaker_dashboard_excludes_past_events_from_confirmation_attention(client):
    organizer = Organizer.objects.create(name='Talks Org', slug='talks-org')
    upcoming = _create_event(organizer, 'talk-future', 'Future Talk Summit', days_offset=15)
    past = _create_event(organizer, 'talk-past', 'Past Talk Summit', days_offset=-20)
    speaker = _create_user('speaker@example.com')

    _create_submission(upcoming, speaker, title='Upcoming Accepted Talk', state=SubmissionStates.ACCEPTED)
    _create_submission(past, speaker, title='Old Unconfirmed Talk', state=SubmissionStates.ACCEPTED)

    client.force_login(speaker)
    response = client.get(reverse('eventyay_common:dashboard'))
    assert response.status_code == 200
    html = response.content.decode()

    assert 'Next up' in html
    assert 'Future Talk Summit' in html
    assert 'My sessions & proposals' in html
    assert 'Upcoming Accepted Talk' in html
    assert 'Session confirmation required' in html
    # Past event accepted talk must not trigger an actionable confirmation card.
    assert 'Confirm your accepted session &quot;Old Unconfirmed Talk&quot;' not in html
    assert 'Organising' not in html


def test_organiser_dashboard_preserves_module_buttons_and_gates_approvals(client):
    organizer = Organizer.objects.create(name='Main Org', slug='main-org')
    upcoming = _create_event(organizer, 'orga-conf', 'Organised Conf', days_offset=20)
    organiser_user = _create_user('orga@example.com')

    team = Team.objects.create(
        organizer=organizer,
        name='Event Managers',
        all_events=True,
        can_create_events=True,
        can_change_event_settings=True,
        can_view_orders=True,
        can_change_orders=True,
    )
    team.members.add(organiser_user)

    _create_order(upcoming, 'buyer@example.com', code='APR01', status=Order.STATUS_PENDING, require_approval=True)

    client.force_login(organiser_user)
    response = client.get(reverse('eventyay_common:dashboard'))
    assert response.status_code == 200
    html = response.content.decode()

    assert 'Next up' in html
    assert 'Organised Conf' in html
    assert 'Your upcoming events' in html
    assert 'Quick actions' in html
    assert 'Organising' in html
    assert 'Main Org' in html
    assert 'Orders awaiting approval' in html
    assert '1 order requires organiser approval.' in html
    # Direct Tickets / Talks / Video quick-action buttons must remain on event cards (#6409 review).
    assert html.count('class="cd-module-btn"') == 3


def test_organiser_without_order_permission_does_not_see_approval_attention(client):
    organizer = Organizer.objects.create(name='Limited Org', slug='limited-org')
    upcoming = _create_event(organizer, 'limited-conf', 'Limited Conf', days_offset=20)
    limited_user = _create_user('limited@example.com')

    team = Team.objects.create(
        organizer=organizer,
        name='Settings Only',
        all_events=True,
        can_create_events=False,
        can_change_event_settings=True,
        can_view_orders=False,
    )
    team.members.add(limited_user)
    _create_order(upcoming, 'buyer@example.com', code='HID01', status=Order.STATUS_PENDING, require_approval=True)

    client.force_login(limited_user)
    response = client.get(reverse('eventyay_common:dashboard'))
    assert response.status_code == 200
    html = response.content.decode()

    assert 'Orders awaiting approval' not in html
    assert 'Create event' not in html


def test_multi_role_dashboard_renders_carousel_for_multiple_attention_items(client):
    organizer = Organizer.objects.create(name='Multi Org', slug='multi-org')
    upcoming = _create_event(organizer, 'multi-conf', 'Multi Role Conf', days_offset=8)
    multi_user = _create_user('multi@example.com', fullname='')

    team = Team.objects.create(
        organizer=organizer,
        name='Organisers',
        all_events=True,
        can_create_events=True,
        can_view_orders=True,
    )
    team.members.add(multi_user)

    _create_order(upcoming, multi_user.email, code='MUL01', status=Order.STATUS_PENDING, require_approval=False)
    _create_submission(upcoming, multi_user, title='Keynote Talk', state=SubmissionStates.ACCEPTED)

    client.force_login(multi_user)
    response = client.get(reverse('eventyay_common:dashboard'))
    assert response.status_code == 200
    html = response.content.decode()

    assert 'data-dashboard-carousel' in html
    assert 'data-carousel-prev' in html
    assert 'data-carousel-next' in html
    assert 'data-carousel-status' in html
    assert 'My tickets' in html
    assert 'My sessions & proposals' in html
    assert 'Organising' in html
    assert 'Recent activity' in html


def test_reviewer_only_links_stay_on_reviews_dashboard(client):
    organizer = Organizer.objects.create(name='Review Org', slug='review-org')
    upcoming = _create_event(organizer, 'review-conf', 'Review Conf', days_offset=14)
    reviewer = _create_user('reviewer@example.com')

    team = Team.objects.create(
        organizer=organizer,
        name='Reviewers',
        all_events=False,
        is_reviewer=True,
    )
    team.limit_events.add(upcoming)
    team.members.add(reviewer)

    client.force_login(reviewer)
    response = client.get(reverse('eventyay_common:dashboard'))
    assert response.status_code == 200
    html = response.content.decode()

    reviews_url = reverse('orga:reviews.dashboard', kwargs={'organizer': organizer.slug, 'event': upcoming.slug})
    event_index_url = reverse(
        'eventyay_common:event.index',
        kwargs={'organizer': organizer.slug, 'event': upcoming.slug},
    )
    assert f'href="{reviews_url}"' in html
    assert f'href="{event_index_url}"' not in html


def test_role_aware_static_assets_exist():
    assert finders.find('eventyay-common/css/role_aware_dashboard.css')
    assert finders.find('eventyay-common/js/dashboard_carousel.js')
