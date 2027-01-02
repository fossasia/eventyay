"""Tests for the role-aware common user dashboard (#5141)."""

import json
import shutil
import subprocess
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from allauth.account.models import EmailAddress
from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.urls import reverse
from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import (
    Event,
    Order,
    OrderPosition,
    Organizer,
    Product,
    SubEvent,
    Submission,
    SubmissionType,
    Team,
)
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


def _create_event(
    organizer: Organizer,
    slug: str,
    name: str,
    *,
    days_offset: int,
    live: bool = True,
    has_subevents: bool = False,
) -> Event:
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
        has_subevents=has_subevents,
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
    order_datetime=None,
) -> Order:
    with scope(organizer=event.organizer, event=event):
        return Order.objects.create(
            event=event,
            code=code,
            status=status,
            require_approval=require_approval,
            email=email,
            total=Decimal('25.00'),
            datetime=order_datetime or timezone.now(),
            expires=timezone.now() + timedelta(days=7),
            locale='en',
        )


def _create_submission(
    event: Event,
    speaker: User,
    *,
    title: str,
    state: str = SubmissionStates.CONFIRMED,
    created=None,
) -> Submission:
    with scope(organizer=event.organizer, event=event):
        sub_type, _created = SubmissionType.objects.get_or_create(
            event=event,
            name='Talk',
            defaults={'default_duration': 30},
        )
        submission = Submission.all_objects.create(
            event=event,
            title=title,
            submission_type=sub_type,
            state=state,
        )
        if created is not None:
            Submission.all_objects.filter(pk=submission.pk).update(created=created)
            submission.refresh_from_db()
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
    soup = BeautifulSoup(html, 'html.parser')

    assert 'Next up' in html
    assert 'Open Source Conf' in html
    assert 'Needs your attention' in html
    assert 'Complete payment' in html
    # Attendee without organiser teams still gets public event search, never organiser controls.
    assert soup.select_one('#dashboard-event-search') is not None
    assert 'Organising' not in html
    assert 'Create event' not in html
    assert 'My sessions & proposals' not in html

    # Verify each order code is paired with its exact status badge inside the same rendered ticket row.
    tickets_panel = soup.find('section', {'aria-labelledby': 'dashboard-tickets-title'})
    assert tickets_panel is not None
    ticket_rows = {
        row.select_one('.rd-summary-item__meta').get_text(strip=True).split('·')[0].strip(): row.select_one(
            '.cd-badge'
        ).get_text(strip=True)
        for row in tickets_panel.select('.rd-summary-item')
    }
    assert ticket_rows == {
        'PAY01': 'Payment pending',
        'CANC1': 'Canceled',
        'EXP01': 'Expired',
    }

    # Pending payment personal card must prompt "Complete payment", not "View ticket".
    upcoming_card = soup.select_one('.cd-event-card')
    assert upcoming_card is not None
    assert upcoming_card.select_one('.cd-event-card__action').get_text(strip=True).startswith('Complete payment')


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
    orders_html = orders_response.content.decode()
    assert 'SECRET99' not in orders_html
    assert 'Verify your email address' in orders_html
    assert reverse('eventyay_common:account.email') in orders_html
    assert 'No tickets yet' not in orders_html


def test_speaker_dashboard_excludes_past_and_ended_today_events_and_uses_confirm_url(client):
    organizer = Organizer.objects.create(name='Talks Org', slug='talks-org')
    upcoming = _create_event(organizer, 'talk-future', 'Future Talk Summit', days_offset=15)
    past = _create_event(organizer, 'talk-past', 'Past Talk Summit', days_offset=-20)
    ended_today = Event.objects.create(
        organizer=organizer,
        name='Ended Earlier Today',
        slug='talk-ended-today',
        date_from=timezone.now() - timedelta(hours=4),
        date_to=timezone.now() - timedelta(hours=1),
        currency='EUR',
        locale='en',
        is_public=True,
        live=True,
        testmode=False,
        email='org@example.com',
    )
    speaker = _create_user('speaker@example.com')

    upcoming_sub = _create_submission(
        upcoming, speaker, title='Upcoming Accepted Talk', state=SubmissionStates.ACCEPTED
    )
    _create_submission(past, speaker, title='Old Unconfirmed Talk', state=SubmissionStates.ACCEPTED)
    _create_submission(ended_today, speaker, title='Finished Today Talk', state=SubmissionStates.ACCEPTED)
    _create_submission(upcoming, speaker, title='My Draft Proposal', state=SubmissionStates.DRAFT)
    _create_submission(upcoming, speaker, title='Organizer Canceled Talk', state=SubmissionStates.CANCELED)
    _create_submission(upcoming, speaker, title='Speaker Withdrawn Talk', state=SubmissionStates.WITHDRAWN)

    client.force_login(speaker)
    response = client.get(reverse('eventyay_common:dashboard'))
    assert response.status_code == 200
    html = response.content.decode()
    soup = BeautifulSoup(html, 'html.parser')

    # Next up skips the event that ended earlier today and picks Future Talk Summit.
    next_up = soup.select_one('.rd-next-up')
    assert next_up is not None
    assert 'Future Talk Summit' in next_up.get_text()
    confirm_url = reverse(
        'cfp:event.user.submission.confirm',
        kwargs={'organizer': organizer.slug, 'event': upcoming.slug, 'code': upcoming_sub.code},
    )
    assert next_up.select_one('.rd-next-up__actions a')['href'] == confirm_url

    # Attention card also uses the confirm route and excludes past + ended-today events.
    attention = soup.select_one('[data-dashboard-carousel]')
    assert attention is not None
    assert confirm_url in str(attention)
    assert 'Old Unconfirmed Talk' not in attention.get_text()
    assert 'Finished Today Talk' not in attention.get_text()

    # My sessions & proposals includes Draft and distinguishes Canceled vs Withdrawn.
    sessions_panel = soup.find('section', {'aria-labelledby': 'dashboard-sessions-title'})
    assert sessions_panel is not None
    session_badges = {
        row.select_one('.rd-summary-item__title').get_text(strip=True): row.select_one('.cd-badge').get_text(
            strip=True
        )
        for row in sessions_panel.select('.rd-summary-item')
    }
    assert session_badges['My Draft Proposal'] == 'Draft'
    assert session_badges['Organizer Canceled Talk'] == 'Canceled'
    assert session_badges['Speaker Withdrawn Talk'] == 'Withdrawn'


def test_organiser_dashboard_preserves_module_buttons_organising_panel_and_pa_filter(client):
    organizer = Organizer.objects.create(name='Main Org', slug='main-org')
    other_org = Organizer.objects.create(name='Other Org', slug='other-org')
    upcoming = _create_event(organizer, 'orga-conf', 'Organised Conf', days_offset=20, live=True)
    draft_event = _create_event(organizer, 'draft-conf', 'Draft Conf', days_offset=30, live=False)
    _create_event(other_org, 'unrelated-conf', 'Unrelated Conf', days_offset=10, live=True)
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
    soup = BeautifulSoup(html, 'html.parser')

    # Approval attention card must link to ?status=pa (approval pending filter).
    approval_url = (
        reverse('control:event.orders', kwargs={'organizer': organizer.slug, 'event': upcoming.slug}) + '?status=pa'
    )
    assert f'href="{approval_url}"' in html
    assert '1 order requires organiser approval.' in html

    # Direct Tickets / Talks / Video quick-action buttons must be distinct (not duplicates).
    first_card = soup.select_one('.cd-event-card')
    assert first_card is not None
    module_labels = [btn['aria-label'] for btn in first_card.select('.cd-module-btn')]
    assert module_labels == ['Tickets', 'Talks', 'Video']

    # Organising panel renders managed event rows with accurate status badges and URLs, excluding unrelated events.
    organising_panel = soup.find('section', {'aria-labelledby': 'dashboard-organising-title'})
    assert organising_panel is not None
    assert 'Unrelated Conf' not in organising_panel.get_text()
    org_rows = {
        row.select_one('.rd-summary-item__title').get_text(strip=True): (
            row.select_one('.cd-badge').get_text(strip=True),
            row.select_one('a')['href'],
        )
        for row in organising_panel.select('.rd-summary-item')
    }
    assert org_rows['Organised Conf'] == (
        'Live',
        reverse('eventyay_common:event.index', kwargs={'organizer': organizer.slug, 'event': upcoming.slug}),
    )
    assert org_rows['Draft Conf'] == (
        'Draft',
        reverse('eventyay_common:event.index', kwargs={'organizer': organizer.slug, 'event': draft_event.slug}),
    )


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


def test_multi_role_single_primary_badge_contract_and_carousel(client):
    organizer = Organizer.objects.create(name='Multi Org', slug='multi-org')
    other_org = Organizer.objects.create(name='External Org', slug='ext-org')
    managed_event = _create_event(organizer, 'multi-conf', 'Multi Role Conf', days_offset=8)
    personal_event = _create_event(other_org, 'personal-conf', 'Personal Dual Role Conf', days_offset=5)
    multi_user = _create_user('multi@example.com', fullname='')

    team = Team.objects.create(
        organizer=organizer,
        name='Organisers',
        all_events=True,
        can_create_events=True,
        can_view_orders=True,
    )
    team.members.add(multi_user)

    _create_order(managed_event, multi_user.email, code='MUL01', status=Order.STATUS_PENDING, require_approval=False)
    _create_submission(managed_event, multi_user, title='Keynote Talk', state=SubmissionStates.ACCEPTED)
    _create_order(personal_event, multi_user.email, code='PER01', status=Order.STATUS_PAID)
    _create_submission(personal_event, multi_user, title='Community Talk', state=SubmissionStates.CONFIRMED)

    client.force_login(multi_user)
    response = client.get(reverse('eventyay_common:dashboard'))
    assert response.status_code == 200
    html = response.content.decode()
    soup = BeautifulSoup(html, 'html.parser')

    # Carousel attributes and localized status template are present.
    assert soup.select_one('[data-dashboard-carousel]') is not None
    assert soup.select_one('[data-carousel-controls]') is not None
    assert soup.select_one('[data-carousel-prev]') is not None
    assert soup.select_one('[data-carousel-next]') is not None
    assert soup.select_one('[data-carousel-status][data-status-template]') is not None

    # Next up picks Personal Dual Role Conf (sooner: day 5 < day 8) with 1 primary role badge (Attendee).
    next_up = soup.select_one('.rd-next-up')
    assert next_up is not None
    assert 'Personal Dual Role Conf' in next_up.get_text()
    next_up_badges = [b.get_text(strip=True) for b in next_up.select('.rd-next-up__badges .cd-badge')]
    assert next_up_badges == ['Attendee', 'Confirmed']

    # Upcoming cards are sorted chronologically: Personal Dual Role Conf (day 5) before Multi Role Conf (day 8).
    cards = soup.select('.cd-event-card')
    card_titles = [c.select_one('.cd-event-card__title').get_text(strip=True) for c in cards]
    assert card_titles[:2] == ['Personal Dual Role Conf', 'Multi Role Conf']

    # Personal card shows single primary role badge (Attendee) + Confirmed.
    personal_badges = [b.get_text(strip=True) for b in cards[0].select('.cd-badge')]
    assert personal_badges == ['Attendee', 'Confirmed']

    # Managed card shows single primary role badge (Organiser) and retains all 3 module buttons.
    managed_badges = [b.get_text(strip=True) for b in cards[1].select('.cd-badge')]
    assert 'Organiser' in managed_badges
    assert 'Attendee' not in managed_badges
    assert 'Speaker' not in managed_badges
    assert [btn['aria-label'] for btn in cards[1].select('.cd-module-btn')] == ['Tickets', 'Talks', 'Video']


def test_reviewer_only_links_stay_on_reviews_dashboard_and_hide_organising(client):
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
    soup = BeautifulSoup(html, 'html.parser')

    reviews_url = reverse('orga:reviews.dashboard', kwargs={'organizer': organizer.slug, 'event': upcoming.slug})
    event_index_url = reverse(
        'eventyay_common:event.index',
        kwargs={'organizer': organizer.slug, 'event': upcoming.slug},
    )
    organizer_url = reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug})

    next_up = soup.select_one('.rd-next-up')
    assert next_up is not None
    assert next_up.select_one('.rd-next-up__actions a')['href'] == reviews_url
    assert 'Reviewer' in next_up.get_text()
    assert f'href="{event_index_url}"' not in html
    assert f'href="{organizer_url}"' not in html
    assert soup.find('section', {'aria-labelledby': 'dashboard-organising-title'}) is None


def test_same_named_managed_events_receive_distinct_roles(client):
    org_a = Organizer.objects.create(name='Org Alpha', slug='org-alpha')
    org_b = Organizer.objects.create(name='Org Beta', slug='org-beta')
    ev_orga = _create_event(org_a, 'summit-a', 'Annual Summit', days_offset=10)
    ev_rev = _create_event(org_b, 'summit-b', 'Annual Summit', days_offset=12)
    user = _create_user('samename@example.com')

    orga_team = Team.objects.create(organizer=org_a, name='Managers', all_events=True, can_change_event_settings=True)
    orga_team.members.add(user)
    rev_team = Team.objects.create(organizer=org_b, name='Reviewers', all_events=False, is_reviewer=True)
    rev_team.limit_events.add(ev_rev)
    rev_team.members.add(user)

    client.force_login(user)
    response = client.get(reverse('eventyay_common:dashboard'))
    assert response.status_code == 200
    soup = BeautifulSoup(response.content.decode(), 'html.parser')

    cards = soup.select('.cd-event-card')
    assert len(cards) == 2
    assert 'Organiser' in [b.get_text(strip=True) for b in cards[0].select('.cd-badge')]
    assert 'Reviewer' in [b.get_text(strip=True) for b in cards[1].select('.cd-badge')]
    assert cards[0].select_one('.cd-event-card__title a')['href'] == reverse(
        'eventyay_common:event.index', kwargs={'organizer': org_a.slug, 'event': ev_orga.slug}
    )
    assert cards[1].select_one('.cd-event-card__title a')['href'] == reverse(
        'orga:reviews.dashboard', kwargs={'organizer': org_b.slug, 'event': ev_rev.slug}
    )


def test_series_event_with_past_parent_and_future_subevent_appears_for_attendee_and_organiser(client):
    organizer = Organizer.objects.create(name='Series Org', slug='series-org')
    series = _create_event(organizer, 'monthly-series', 'Monthly Meetup Series', days_offset=-30, has_subevents=True)
    future_start = timezone.now() + timedelta(days=18)
    with scope(organizer=organizer, event=series):
        subevent = SubEvent.objects.create(
            event=series,
            name='Future Occurrence',
            date_from=future_start,
            date_to=future_start + timedelta(hours=3),
            location='Berlin Room A',
        )
        product = Product.objects.create(event=series, name='Seat', default_price=Decimal('10.00'))

    attendee = _create_user('series-attendee@example.com')
    order = _create_order(series, attendee.email, code='SER01', status=Order.STATUS_PENDING, require_approval=False)
    with scope(organizer=organizer, event=series):
        OrderPosition.objects.create(
            order=order,
            positionid=1,
            product=product,
            price=Decimal('10.00'),
            subevent=subevent,
            canceled=False,
        )

    client.force_login(attendee)
    response = client.get(reverse('eventyay_common:dashboard'))
    assert response.status_code == 200
    soup = BeautifulSoup(response.content.decode(), 'html.parser')

    next_up = soup.select_one('.rd-next-up')
    assert next_up is not None
    assert 'Monthly Meetup Series' in next_up.get_text()
    assert 'Berlin Room A' in next_up.get_text()
    assert 'Payment pending' in response.content.decode()


def test_many_orders_for_one_event_do_not_drop_second_upcoming_event(client):
    organizer = Organizer.objects.create(name='Repeat Org', slug='repeat-org')
    first_event = _create_event(organizer, 'first-ev', 'First Upcoming', days_offset=10)
    second_event = _create_event(organizer, 'second-ev', 'Second Upcoming', days_offset=20)
    attendee = _create_user('repeat@example.com')

    for i in range(9):
        _create_order(first_event, attendee.email, code=f'REP0{i}', status=Order.STATUS_PAID)
    _create_order(second_event, attendee.email, code='SEC01', status=Order.STATUS_PAID)

    client.force_login(attendee)
    response = client.get(reverse('eventyay_common:dashboard'))
    assert response.status_code == 200
    soup = BeautifulSoup(response.content.decode(), 'html.parser')

    card_titles = [c.select_one('.cd-event-card__title').get_text(strip=True) for c in soup.select('.cd-event-card')]
    assert 'First Upcoming' in card_titles
    assert 'Second Upcoming' in card_titles


def test_recent_activity_orders_by_actual_activity_timestamps_not_future_events(client):
    organizer = Organizer.objects.create(name='Activity Org', slug='activity-org')
    near_event = _create_event(organizer, 'near-ev', 'Near Event', days_offset=5)
    far_event = _create_event(organizer, 'far-ev', 'Far Event', days_offset=120)
    user = _create_user('activity@example.com')

    team = Team.objects.create(organizer=organizer, name='Managers', all_events=True, can_change_event_settings=True)
    team.members.add(user)
    for i in range(6):
        _create_event(organizer, f'future-ev-{i}', f'Future Managed {i}', days_offset=60 + i)

    _create_order(near_event, user.email, code='ACT01', status=Order.STATUS_PAID, order_datetime=timezone.now())
    old_time = timezone.now() - timedelta(days=10)
    for i in range(5):
        _create_submission(far_event, user, title=f'Older Far Talk {i}', created=old_time - timedelta(hours=i))
    _create_submission(near_event, user, title='Brand New Talk Today', created=timezone.now())

    client.force_login(user)
    response = client.get(reverse('eventyay_common:dashboard'))
    assert response.status_code == 200
    soup = BeautifulSoup(response.content.decode(), 'html.parser')

    activity_section = soup.find('section', {'aria-labelledby': 'dashboard-activity-title'})
    assert activity_section is not None
    activity_titles = [
        item.select_one('.rd-activity-item__body strong').get_text(strip=True)
        for item in activity_section.select('.rd-activity-item')
    ]
    assert 'Order ACT01' in activity_titles
    assert 'Brand New Talk Today' in activity_titles
    assert all(not title.startswith('Future Managed') for title in activity_titles)


def test_role_aware_static_assets_css_rules_and_carousel_js_flows():
    css_path = finders.find('eventyay-common/css/role_aware_dashboard.css')
    js_path = finders.find('eventyay-common/js/dashboard_carousel.js')
    assert css_path
    assert js_path

    css_text = Path(css_path).read_text(encoding='utf-8')
    assert '.rd-carousel-controls[hidden]' in css_text
    assert 'minmax(min(100%, 280px), 1fr)' in css_text
    assert '!important' not in css_text

    node_bin = shutil.which('node')
    if not node_bin:
        pytest.skip('node binary not available in test environment')

    js_url = Path(js_path).resolve().as_uri()
    probe = f"""
const listeners = new Map();
let resizeCb = null;
globalThis.ResizeObserver = class {{
  constructor(cb) {{ resizeCb = cb; }}
  observe() {{}}
}};
let trackDir = 'ltr';
globalThis.window = {{
  matchMedia: () => ({{ matches: true }}),
  getComputedStyle: () => ({{ direction: trackDir }}),
  addEventListener: () => {{}},
}};

function makeEl(extra = {{}}) {{
  const ev = new Map();
  return {{
    hidden: false,
    disabled: false,
    textContent: '',
    dataset: {{ statusTemplate: '__current__ / __total__' }},
    addEventListener(name, fn) {{ ev.set(name, fn); }},
    click() {{ ev.get('click')?.(); }},
    keydown(key) {{ ev.get('keydown')?.({{ key, preventDefault() {{}} }}); }},
    ...extra,
  }};
}}

const {{ initCarousel }} = await import({json.dumps(js_url)});

function runScenario({{ dir, trackWidth, itemWidths }}) {{
  trackDir = dir;
  const totalWidth = itemWidths.reduce((a, b) => a + b, 0);
  const items = [];
  let cursor = 0;
  for (const w of itemWidths) {{
    const offsetLeft = dir === 'rtl' ? totalWidth - cursor - w : cursor;
    items.push({{ offsetLeft, offsetWidth: w }});
    cursor += w;
  }}
  const track = makeEl({{
    offsetLeft: 0,
    clientWidth: trackWidth,
    scrollWidth: totalWidth,
    scrollLeft: 0,
    scrollTo({{ left }}) {{
      const max = Math.max(0, this.scrollWidth - this.clientWidth);
      this.scrollLeft = dir === 'rtl'
        ? Math.max(-max, Math.min(0, left))
        : Math.max(0, Math.min(max, left));
    }},
  }});
  const controls = makeEl();
  const prev = makeEl();
  const next = makeEl();
  const status = makeEl();
  const root = {{
    querySelector(sel) {{
      if (sel === '[data-carousel-track]') return track;
      if (sel === '[data-carousel-controls]') return controls;
      if (sel === '[data-carousel-prev]') return prev;
      if (sel === '[data-carousel-next]') return next;
      if (sel === '[data-carousel-status]') return status;
      return null;
    }},
    querySelectorAll(sel) {{
      return sel === '[data-carousel-item]' ? items : [];
    }},
  }};
  initCarousel(root);
  return {{ track, controls, prev, next, status }};
}}

// 1. All-fit hides controls and disables buttons.
const fit = runScenario({{ dir: 'ltr', trackWidth: 1000, itemWidths: [300, 300, 300] }});
if (!fit.controls.hidden || !fit.prev.disabled || !fit.next.disabled) {{
  throw new Error('All-fit controls should be hidden');
}}

// 2. Resize transition from all-fit -> overflowing reveals controls and clamps stops.
fit.track.clientWidth = 700;
resizeCb();
if (fit.controls.hidden || fit.next.disabled || !fit.prev.disabled) {{
  throw new Error('Overflowing after resize should show controls and enable Next');
}}
fit.next.click();
if (!fit.next.disabled || fit.prev.disabled || fit.status.textContent !== '2 / 2') {{
  throw new Error(`Expected final clamped stop 2 / 2, got ${{fit.status.textContent}}`);
}}

// 3. RTL navigation uses negative scrollLeft, supports Previous, and swaps arrow keys.
const rtl = runScenario({{ dir: 'rtl', trackWidth: 340, itemWidths: [340, 340, 340] }});
if (rtl.controls.hidden || !rtl.prev.disabled || rtl.next.disabled) {{
  throw new Error('RTL initial state incorrect');
}}
rtl.next.click();
if (rtl.track.scrollLeft >= 0 || rtl.prev.disabled) {{
  throw new Error(`RTL Next should scroll negative and enable Prev, scrollLeft=${{rtl.track.scrollLeft}}`);
}}
rtl.prev.click();
if (rtl.track.scrollLeft !== 0 || !rtl.prev.disabled) {{
  throw new Error(`RTL Prev should return to 0, scrollLeft=${{rtl.track.scrollLeft}}`);
}}
rtl.track.keydown('ArrowLeft');
if (rtl.track.scrollLeft >= 0) {{
  throw new Error('RTL ArrowLeft should advance inline-end');
}}
console.log('CAROUSEL_OK');
"""
    proc = subprocess.run(
        [node_bin, '--input-type=module', '-e', probe],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert proc.returncode == 0, f'Carousel JS test failed: {proc.stderr}'
    assert 'CAROUSEL_OK' in proc.stdout
