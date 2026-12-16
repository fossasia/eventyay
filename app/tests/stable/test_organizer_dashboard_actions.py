"""Tests for actionable notifications on the organizer dashboard."""

from datetime import timedelta
from decimal import Decimal

import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django_scopes import scope, scopes_disabled

from eventyay.base.models import (
    Event,
    Order,
    OrderPayment,
    OrderRefund,
    QueuedMail,
    Review,
    ReviewPhase,
    Room,
    Submission,
    SubmissionStates,
    SubmissionType,
    TalkSlot,
    Team,
    Track,
    User,
)
from eventyay.base.models.orders import CancellationRequest


def _create_live_event(organizer, name: str, slug: str, days_ahead: int = 15) -> Event:
    now = timezone.now()
    event = Event.objects.create(
        organizer=organizer,
        name=name,
        slug=slug,
        date_from=now + timedelta(days=days_ahead),
        date_to=now + timedelta(days=days_ahead + 2),
        currency='USD',
        live=True,
    )
    event.build_initial_data()
    return event


def _cards_by_title(html: str) -> dict[str, dict]:
    soup = BeautifulSoup(html, 'html.parser')
    cards: dict[str, dict] = {}
    for article in soup.select('.od-action-grid > .od-action-card'):
        title_el = article.select_one('.od-action-title')
        count_el = article.select_one('.od-action-count')
        actions_el = article.select_one('.od-action-actions')
        btn_el = article.select_one('.od-action-btn')
        assert title_el and count_el and actions_el
        events = []
        for li in article.select('.od-action-event-item'):
            link_el = li.select_one('.od-action-event-link')
            if not link_el:
                continue
            name_el = link_el.select_one('.od-action-event-name')
            meta_el = link_el.select_one('.od-action-event-meta')
            meta_text = meta_el.get_text(' ', strip=True).removesuffix('>').strip() if meta_el else ''
            events.append(
                {
                    'name': name_el.get_text(strip=True) if name_el else link_el.get_text(strip=True),
                    'url': link_el['href'],
                    'meta': meta_text,
                }
            )
        cards[title_el.get_text(strip=True)] = {
            'count': int(count_el.get_text(strip=True)),
            'cta_text': btn_el.get_text(strip=True) if btn_el else None,
            'cta_url': btn_el['href'] if btn_el else None,
            'events': events,
            'more': article.select_one('.od-action-more > summary'),
        }
    return cards


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL='https://testserver')
def test_single_event_actions_link_directly_to_filtered_views(organizer_client, organizer, event, team):
    with scopes_disabled():
        event.name = 'Single Summit'
        event.live = True
        event.build_initial_data()
        event.save()
        team.can_change_orders = True
        team.can_change_submissions = True
        team.is_reviewer = True
        team.save()

        sub_type = event.cfp.default_type or SubmissionType.objects.create(event=event, name='Talk')
        now = timezone.now()

        # Pending approval order
        Order.objects.create(
            event=event,
            code='SINGLE1',
            status=Order.STATUS_PENDING,
            require_approval=True,
            datetime=now,
            total=Decimal('25.00'),
            locale='en',
        )

        # Pending refund
        paid_order = Order.objects.create(
            event=event,
            code='SINGLEREF',
            status=Order.STATUS_PAID,
            datetime=now,
            total=Decimal('25.00'),
            locale='en',
        )
        payment = OrderPayment.objects.create(
            order=paid_order,
            local_id=1,
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=Decimal('25.00'),
            provider='manual',
            payment_date=now,
        )
        OrderRefund.objects.create(
            order=paid_order,
            payment=payment,
            local_id=1,
            state=OrderRefund.REFUND_STATE_CREATED,
            source=OrderRefund.REFUND_SOURCE_ADMIN,
            amount=Decimal('25.00'),
            provider='manual',
        )

        # Cancellation request
        cancel_order = Order.objects.create(
            event=event,
            code='SINGLECAN',
            status=Order.STATUS_PAID,
            datetime=now,
            total=Decimal('25.00'),
            locale='en',
        )
        CancellationRequest.objects.create(
            order=cancel_order,
            cancellation_fee=Decimal('0.00'),
        )

        with scope(organizer=organizer, event=event):
            Submission.objects.create(
                event=event,
                title='Submitted Proposal',
                state=SubmissionStates.SUBMITTED,
                submission_type=sub_type,
                content_locale='en',
            )
            Submission.objects.create(
                event=event,
                title='Accepted Session',
                state=SubmissionStates.ACCEPTED,
                submission_type=sub_type,
                content_locale='en',
            )
            confirmed = Submission.objects.create(
                event=event,
                title='Confirmed Unscheduled',
                state=SubmissionStates.CONFIRMED,
                submission_type=sub_type,
                content_locale='en',
            )
            TalkSlot.objects.create(
                submission=confirmed,
                schedule=event.wip_schedule,
                is_visible=True,
            )
            QueuedMail.objects.create(
                event=event,
                to='speaker@example.com',
                subject='Pending notification',
                text='Hello',
                is_draft=False,
                is_system_notice=False,
            )

    dashboard_url = reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug})
    response = organizer_client.get(f'{dashboard_url}?refresh=1')
    assert response.status_code == 200
    cards = _cards_by_title(response.content.decode())

    orders_base = reverse(
        'control:event.orders',
        kwargs={'organizer': organizer.slug, 'event': event.slug},
    )
    expected_orders_pa = f'{orders_base}?status=pa'
    expected_refunds = reverse(
        'control:event.orders.refunds',
        kwargs={'organizer': organizer.slug, 'event': event.slug},
    )
    expected_cancel = f'{orders_base}?status=rc'
    expected_reviews = f'{event.orga_urls.reviews}?state=submitted'
    expected_unconfirmed = f'{event.orga_urls.submissions}?state=accepted'
    expected_schedule = str(event.orga_urls.schedule)
    expected_outbox = str(event.orga_urls.outbox)

    assert cards['Orders need approval']['count'] == 1
    assert cards['Orders need approval']['cta_url'] is None
    assert cards['Orders need approval']['events'][0]['url'] == expected_orders_pa

    assert cards['Pending refunds']['count'] == 1
    assert cards['Pending refunds']['events'][0]['url'] == expected_refunds

    assert cards['Cancellation requests']['count'] == 1
    assert cards['Cancellation requests']['events'][0]['url'] == expected_cancel

    assert cards['Proposals requiring review']['count'] == 1
    assert cards['Proposals requiring review']['events'][0]['url'] == expected_reviews

    assert cards['Sessions requiring confirmation']['count'] == 1
    assert cards['Sessions requiring confirmation']['events'][0]['url'] == expected_unconfirmed

    assert cards['Unscheduled sessions']['count'] == 1
    assert cards['Unscheduled sessions']['events'][0]['url'] == expected_schedule

    assert cards['Pending emails']['count'] == 1
    assert cards['Pending emails']['events'][0]['url'] == expected_outbox


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL='https://testserver')
def test_multiple_events_show_per_event_counts_and_update_on_resolution(
    organizer_client, organizer, event, team
):
    with scopes_disabled():
        event.name = 'Wikimania 2027'
        event.live = True
        event.save()
        event_b = _create_live_event(organizer, 'WikiConference', 'wikiconf', days_ahead=25)
        draft_a = Event.objects.create(
            organizer=organizer,
            name='Draft One',
            slug='draft-one',
            date_from=timezone.now() + timedelta(days=40),
            live=False,
            currency='USD',
        )
        draft_b = Event.objects.create(
            organizer=organizer,
            name='Draft Two',
            slug='draft-two',
            date_from=timezone.now() + timedelta(days=50),
            live=False,
            currency='USD',
        )
        team.can_change_orders = True
        team.can_change_event_settings = True
        team.save()

        now = timezone.now()
        order_a = Order.objects.create(
            event=event,
            code='MULTI1',
            status=Order.STATUS_PENDING,
            require_approval=True,
            datetime=now,
            total=Decimal('10.00'),
            locale='en',
        )
        order_b1 = Order.objects.create(
            event=event_b,
            code='MULTI2',
            status=Order.STATUS_PENDING,
            require_approval=True,
            datetime=now,
            total=Decimal('10.00'),
            locale='en',
        )
        order_b2 = Order.objects.create(
            event=event_b,
            code='MULTI3',
            status=Order.STATUS_PENDING,
            require_approval=True,
            datetime=now,
            total=Decimal('10.00'),
            locale='en',
        )

    dashboard_url = reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug})
    events_url = reverse('eventyay_common:organizer.events', kwargs={'organizer': organizer.slug})
    response = organizer_client.get(f'{dashboard_url}?refresh=1')
    assert response.status_code == 200
    cards = _cards_by_title(response.content.decode())

    approval_card = cards['Orders need approval']
    assert approval_card['count'] == 3
    assert approval_card['cta_url'] is None
    assert [(item['name'], item['meta']) for item in approval_card['events']] == [
        ('WikiConference', '2 pending orders'),
        ('Wikimania 2027', '1 pending order'),
    ]
    assert approval_card['events'][0]['url'].endswith(
        f'/control/event/{organizer.slug}/{event_b.slug}/orders/?status=pa'
    )
    assert approval_card['events'][1]['url'].endswith(
        f'/control/event/{organizer.slug}/{event.slug}/orders/?status=pa'
    )

    draft_card = cards['Draft events incomplete']
    assert draft_card['count'] == 2
    assert draft_card['cta_url'] == f'{events_url}?status=draft'
    assert {item['name'] for item in draft_card['events']} == {draft_a.name, draft_b.name}

    # Resolve all pending approvals and verify the card is removed.
    with scopes_disabled():
        Order.objects.filter(pk__in=[order_a.pk, order_b1.pk, order_b2.pk]).update(
            status=Order.STATUS_PAID,
            require_approval=False,
        )

    updated = organizer_client.get(f'{dashboard_url}?refresh=1')
    assert updated.status_code == 200
    updated_cards = _cards_by_title(updated.content.decode())
    assert 'Orders need approval' not in updated_cards


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL='https://testserver')
def test_action_required_respects_permissions_and_track_limits(client, organizer, event):
    with scopes_disabled():
        event.name = 'Perm Event A'
        event.live = True
        event.build_initial_data()
        event.save()
        event_b = _create_live_event(organizer, 'Perm Event B', 'perm-event-b', days_ahead=25)
        now = timezone.now()

        # Orders needing approval on both events.
        for idx, ev in enumerate((event, event_b), start=1):
            Order.objects.create(
                event=ev,
                code=f'PERM{idx}',
                status=Order.STATUS_PENDING,
                require_approval=True,
                datetime=now,
                total=Decimal('15.00'),
                locale='en',
            )

        # Read-only orders + event_a only team member should see NO actionable order/draft cards.
        limited_user = User.objects.create_user(
            email='readonly@example.com',
            password='pass',
            fullname='Read Only',
            locale='en',
        )
        readonly_team = Team.objects.create(
            organizer=organizer,
            name='Readonly Orders',
            all_events=False,
            can_view_orders=True,
            can_change_orders=False,
            can_change_event_settings=False,
        )
        readonly_team.limit_events.add(event)
        readonly_team.members.add(limited_user)

        # Reviewer-only user with track limit on event_a should only see reviews in allowed track.
        reviewer_user = User.objects.create_user(
            email='reviewer@example.com',
            password='pass',
            fullname='Track Reviewer',
            locale='en',
        )
        with scope(organizer=organizer, event=event):
            allowed_track = Track.objects.create(event=event, name='Allowed Track')
            hidden_track = Track.objects.create(event=event, name='Hidden Track')
            phase = event.review_phases.first() or ReviewPhase.objects.create(event=event, name='Review')
            phase.is_active = True
            phase.save()
            sub_type = event.cfp.default_type
            sub_allowed = Submission.objects.create(
                event=event,
                title='Allowed Proposal',
                state=SubmissionStates.SUBMITTED,
                submission_type=sub_type,
                track=allowed_track,
                content_locale='en',
            )
            Submission.objects.create(
                event=event,
                title='Hidden Track Proposal',
                state=SubmissionStates.SUBMITTED,
                submission_type=sub_type,
                track=hidden_track,
                content_locale='en',
            )
            sub_reviewed = Submission.objects.create(
                event=event,
                title='Already Reviewed',
                state=SubmissionStates.SUBMITTED,
                submission_type=sub_type,
                track=allowed_track,
                content_locale='en',
            )
            Review.objects.create(submission=sub_reviewed, user=reviewer_user, score=5)

        with scope(organizer=organizer, event=event_b):
            Submission.objects.create(
                event=event_b,
                title='Other Event Proposal',
                state=SubmissionStates.SUBMITTED,
                submission_type=event_b.cfp.default_type,
                content_locale='en',
            )

        reviewer_team = Team.objects.create(
            organizer=organizer,
            name='Track Reviewers',
            all_events=False,
            is_reviewer=True,
        )
        reviewer_team.limit_events.add(event)
        reviewer_team.limit_tracks.add(allowed_track)
        reviewer_team.members.add(reviewer_user)

    dashboard_url = reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug})

    client.force_login(limited_user)
    readonly_resp = client.get(f'{dashboard_url}?refresh=1')
    assert readonly_resp.status_code == 200
    readonly_cards = _cards_by_title(readonly_resp.content.decode())
    assert 'Orders need approval' not in readonly_cards
    assert 'Draft events incomplete' not in readonly_cards
    assert 'Proposals requiring review' not in readonly_cards

    client.force_login(reviewer_user)
    reviewer_resp = client.get(f'{dashboard_url}?refresh=1')
    assert reviewer_resp.status_code == 200
    reviewer_cards = _cards_by_title(reviewer_resp.content.decode())
    assert 'Orders need approval' not in reviewer_cards
    assert reviewer_cards['Proposals requiring review']['count'] == 1
    assert reviewer_cards['Proposals requiring review']['events'][0]['name'] == event.name
    assert sub_allowed.event.slug in reviewer_cards['Proposals requiring review']['events'][0]['url']


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL='https://testserver')
def test_action_card_caps_visible_events_with_compact_overflow(organizer_client, organizer, event, team):
    with scopes_disabled():
        event.name = 'Alpha Event'
        event.live = True
        event.save()
        team.can_change_orders = True
        team.save()

        now = timezone.now()
        events = [event] + [
            _create_live_event(organizer, f'Event {idx}', f'ev-{idx}', days_ahead=10 + idx)
            for idx in range(2, 7)
        ]
        for idx, ev in enumerate(events):
            Order.objects.create(
                event=ev,
                code=f'OVF{idx}',
                status=Order.STATUS_PENDING,
                require_approval=True,
                datetime=now,
                total=Decimal('10.00'),
                locale='en',
            )

    dashboard_url = reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug})
    response = organizer_client.get(f'{dashboard_url}?refresh=1')
    assert response.status_code == 200
    html = response.content.decode()
    soup = BeautifulSoup(html, 'html.parser')
    card = soup.select_one('.od-action-grid > .od-action-card')
    assert card is not None
    # Direct top-level list has 4 visible events, overflow holds the remaining 2.
    visible_items = card.select('.od-action-actions > .od-action-events > .od-action-event-item')
    overflow_items = card.select('.od-action-more .od-action-event-item')
    more_summary = card.select_one('.od-action-more > summary')
    assert len(visible_items) == 4
    assert len(overflow_items) == 2
    assert more_summary is not None
    assert '+2 more events' in more_summary.get_text(strip=True)
    visible_names = [li.select_one('.od-action-event-name').get_text(strip=True) for li in visible_items]
    overflow_names = [li.select_one('.od-action-event-name').get_text(strip=True) for li in overflow_items]
    all_names = visible_names + overflow_names
    assert len(all_names) == 6
    assert set(all_names) == {ev.name for ev in events}


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL='https://testserver')
def test_transit_refunds_unslotted_sessions_and_submission_manager_with_active_review(
    organizer_client, organizer, event, team
):
    with scopes_disabled():
        event.name = 'Edge Case Event'
        event.live = True
        event.build_initial_data()
        event.save()
        # Submission manager is NOT a reviewer, even though review phase is active.
        team.can_change_orders = True
        team.can_change_submissions = True
        team.is_reviewer = False
        team.save()

        now = timezone.now()
        paid_order = Order.objects.create(
            event=event,
            code='TRANSIT1',
            status=Order.STATUS_PAID,
            datetime=now,
            total=Decimal('30.00'),
            locale='en',
        )
        payment = OrderPayment.objects.create(
            order=paid_order,
            local_id=1,
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=Decimal('30.00'),
            provider='manual',
            payment_date=now,
        )
        OrderRefund.objects.create(
            order=paid_order,
            payment=payment,
            local_id=1,
            state=OrderRefund.REFUND_STATE_TRANSIT,
            source=OrderRefund.REFUND_SOURCE_ADMIN,
            amount=Decimal('30.00'),
            provider='manual',
        )

        with scope(organizer=organizer, event=event):
            phase = event.review_phases.first() or ReviewPhase.objects.create(event=event, name='Review')
            phase.is_active = True
            phase.save()
            sub_type = event.cfp.default_type
            Submission.objects.create(
                event=event,
                title='Active Phase Submitted Proposal',
                state=SubmissionStates.SUBMITTED,
                submission_type=sub_type,
                content_locale='en',
            )
            # Confirmed submission with NO TalkSlot row at all on wip_schedule.
            Submission.objects.create(
                event=event,
                title='Unslotted Confirmed Session',
                state=SubmissionStates.CONFIRMED,
                submission_type=sub_type,
                content_locale='en',
            )
            # Scheduled break slot (submission=None) must not hide unscheduled sessions.
            room = Room.objects.create(event=event, name='Main Hall')
            TalkSlot.objects.create(
                schedule=event.wip_schedule,
                submission=None,
                room=room,
                start=now + timedelta(days=1),
                end=now + timedelta(days=1, hours=1),
                is_visible=True,
            )
            # Partially placed multi-slot confirmed session (1 placed + 1 unplaced visible slot).
            multi_slot_sub = Submission.objects.create(
                event=event,
                title='Multi-Slot Confirmed Session',
                state=SubmissionStates.CONFIRMED,
                submission_type=sub_type,
                content_locale='en',
            )
            TalkSlot.objects.create(
                schedule=event.wip_schedule,
                submission=multi_slot_sub,
                room=room,
                start=now + timedelta(days=1, hours=2),
                end=now + timedelta(days=1, hours=3),
                is_visible=True,
            )
            TalkSlot.objects.create(
                schedule=event.wip_schedule,
                submission=multi_slot_sub,
                is_visible=True,
            )

    dashboard_url = reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug})
    response = organizer_client.get(f'{dashboard_url}?refresh=1')
    assert response.status_code == 200
    cards = _cards_by_title(response.content.decode())

    assert cards['Pending refunds']['count'] == 1
    assert cards['Unscheduled sessions']['count'] == 2
    assert cards['Proposals requiring review']['count'] == 1
    assert (
        cards['Proposals requiring review']['events'][0]['url']
        == f'{event.orga_urls.reviews}?state=submitted&review-count=0,0'
    )

    # Deactivate review phase -> fallback links directly to submissions workflow.
    with scopes_disabled():
        ReviewPhase.objects.filter(event=event).update(is_active=False)
    fallback_resp = organizer_client.get(f'{dashboard_url}?refresh=1')
    assert fallback_resp.status_code == 200
    fallback_cards = _cards_by_title(fallback_resp.content.decode())
    assert (
        fallback_cards['Proposals requiring review']['events'][0]['url']
        == f'{event.orga_urls.submissions}?state=submitted'
    )


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL='https://testserver')
def test_reviewer_only_on_draft_event_sees_open_reviews_and_respects_can_review(
    client, organizer, event
):
    with scopes_disabled():
        event.name = 'Draft Review Event'
        event.live = False
        event.build_initial_data()
        event.save()

        reviewer_user = User.objects.create_user(
            email='draft-reviewer@example.com',
            password='pass',
            fullname='Draft Reviewer',
            locale='en',
        )
        reviewer_team = Team.objects.create(
            organizer=organizer,
            name='Draft Reviewers',
            all_events=True,
            is_reviewer=True,
        )
        reviewer_team.members.add(reviewer_user)

        with scope(organizer=organizer, event=event):
            phase = event.review_phases.first() or ReviewPhase.objects.create(event=event, name='Review')
            phase.is_active = True
            phase.can_review = True
            phase.save()
            Submission.objects.create(
                event=event,
                title='Draft Event Proposal',
                state=SubmissionStates.SUBMITTED,
                submission_type=event.cfp.default_type,
                content_locale='en',
            )

    dashboard_url = reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug})
    client.force_login(reviewer_user)

    open_resp = client.get(f'{dashboard_url}?refresh=1')
    assert open_resp.status_code == 200
    assert open_resp.context['is_onboarding'] is False
    open_cards = _cards_by_title(open_resp.content.decode())
    assert open_cards['Proposals requiring review']['count'] == 1

    # When can_review is False on active phase, reviewer cannot submit reviews so card is omitted.
    with scopes_disabled():
        ReviewPhase.objects.filter(event=event).update(can_review=False)
    closed_resp = client.get(f'{dashboard_url}?refresh=1')
    assert closed_resp.status_code == 200
    closed_cards = _cards_by_title(closed_resp.content.decode())
    assert 'Proposals requiring review' not in closed_cards
