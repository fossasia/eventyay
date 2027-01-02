"""Tests for actionable notifications on the organizer dashboard."""

from datetime import timedelta
from decimal import Decimal

import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django_scopes import scope, scopes_disabled

from eventyay.api.serializers.schedule import TalkSlotSerializer
from eventyay.base.models import (
    Event,
    Order,
    QueuedMail,
    ReviewPhase,
    Room,
    Submission,
    SubmissionStates,
    TalkSlot,
    Team,
    Track,
    User,
)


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


def _pending_approval_order(event, code: str) -> Order:
    return Order.objects.create(
        event=event,
        code=code,
        status=Order.STATUS_PENDING,
        require_approval=True,
        datetime=timezone.now(),
        total=Decimal('10.00'),
        locale='en',
    )


def _cards_by_title(html: str) -> dict[str, dict]:
    soup = BeautifulSoup(html, 'html.parser')
    cards: dict[str, dict] = {}
    for article in soup.select('.od-action-grid > .od-action-card'):
        btn_el = article.select_one('.od-action-btn')
        cards[article.select_one('.od-action-title').get_text(strip=True)] = {
            'count': int(article.select_one('.od-action-count').get_text(strip=True)),
            'cta_url': btn_el['href'] if btn_el else '',
            'empty_footer': article.select_one('.od-action-hint[aria-hidden=true]') is not None,
            'events': [
                {
                    'name': li.select_one('.od-action-event-link').get_text(strip=True),
                    'url': li.select_one('.od-action-event-link')['href'],
                    'meta': li.select_one('.od-action-event-meta').get_text(strip=True)
                    if li.select_one('.od-action-event-meta')
                    else '',
                }
                for li in article.select('.od-action-event-item')
                if li.select_one('.od-action-event-link')
            ],
        }
    return cards


def _dashboard_cards(client, organizer) -> dict[str, dict]:
    dashboard_url = reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug})
    response = client.get(f'{dashboard_url}?refresh=1')
    assert response.status_code == 200
    return _cards_by_title(response.content.decode())


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL='https://testserver')
def test_single_event_actions_link_directly_to_filtered_views(organizer_client, organizer, event, team):
    with scopes_disabled():
        event.live = True
        event.build_initial_data()
        event.save()
        team.can_change_orders = True
        team.can_change_submissions = True
        team.is_reviewer = True
        team.save()
        _pending_approval_order(event, 'SINGLE1')
        with scope(event=event):
            Submission.objects.create(
                event=event,
                title='Submitted Proposal',
                state=SubmissionStates.SUBMITTED,
                submission_type=event.cfp.default_type,
                content_locale='en',
            )

    cards = _dashboard_cards(organizer_client, organizer)

    orders_url = reverse('control:event.orders', kwargs={'organizer': organizer.slug, 'event': event.slug})
    assert cards['Orders need approval']['count'] == 1
    assert cards['Orders need approval']['cta_url'] == f'{orders_url}?status=pa'
    assert cards['Proposals requiring review']['count'] == 1
    assert (
        cards['Proposals requiring review']['cta_url']
        == f'{event.orga_urls.reviews}?state=submitted&missing_reviews=1'
    )


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL='https://testserver')
def test_multiple_events_show_per_event_counts_and_disappear_on_resolution(
    organizer_client, organizer, event, team
):
    with scopes_disabled():
        event.name = 'Wikimania 2027'
        event.live = True
        event.save()
        event_b = _create_live_event(organizer, 'WikiConference', 'wikiconf', days_ahead=25)
        team.can_change_orders = True
        team.save()
        orders = [
            _pending_approval_order(event, 'MULTI1'),
            _pending_approval_order(event_b, 'MULTI2'),
            _pending_approval_order(event_b, 'MULTI3'),
        ]

    approval_card = _dashboard_cards(organizer_client, organizer)['Orders need approval']
    assert approval_card['count'] == 3
    assert approval_card['cta_url'] == ''
    assert approval_card['empty_footer']  # Multi-event cards have no misleading aggregate CTA.
    assert [(item['name'], item['meta']) for item in approval_card['events']] == [
        ('WikiConference', '2 pending orders'),
        ('Wikimania 2027', '1 pending order'),
    ]
    assert approval_card['events'][0]['url'].endswith(f'/{event_b.slug}/orders/?status=pa')
    assert approval_card['events'][1]['url'].endswith(f'/{event.slug}/orders/?status=pa')

    with scopes_disabled():
        Order.objects.filter(pk__in=[order.pk for order in orders]).update(
            status=Order.STATUS_PAID, require_approval=False
        )
    assert 'Orders need approval' not in _dashboard_cards(organizer_client, organizer)


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL='https://testserver')
def test_review_card_destinations_match_counts_for_split_manager_and_reviewer_tracks(client, organizer, event):
    with scopes_disabled():
        event.live = True
        event.build_initial_data()
        event.save()
        user = User.objects.create_user(email='split@example.com', password='pass', fullname='Split', locale='en')
        with scope(event=event):
            track_a = Track.objects.create(event=event, name='Track A')
            track_b = Track.objects.create(event=event, name='Track B')
            phase = event.review_phases.first() or ReviewPhase.objects.create(event=event, name='Review')
            phase.is_active = True
            phase.can_review = True
            phase.proposal_visibility = 'assigned'
            phase.save()

            def submit(title, track):
                return Submission.objects.create(
                    event=event,
                    title=title,
                    state=SubmissionStates.SUBMITTED,
                    submission_type=event.cfp.default_type,
                    track=track,
                    content_locale='en',
                )

            submit('Managed Track A Proposal', track_a)
            submit('Assigned Track B Proposal', track_b).assigned_reviewers.add(user)
            submit('Unassigned Track B Proposal', track_b)
            accepted_a = submit('Accepted Track A Proposal', track_a)
            accepted_a.state = SubmissionStates.ACCEPTED
            accepted_a.save(update_fields=['state'])
            accepted_b = submit('Accepted Track B Proposal', track_b)
            accepted_b.state = SubmissionStates.ACCEPTED
            accepted_b.save(update_fields=['state'])

        manager_team = Team.objects.create(
            organizer=organizer, name='Track A Managers', all_events=False, can_change_submissions=True
        )
        reviewer_team = Team.objects.create(
            organizer=organizer, name='Track B Reviewers', all_events=False, is_reviewer=True
        )
        for team, track in ((manager_team, track_a), (reviewer_team, track_b)):
            team.limit_events.add(event)
            team.limit_tracks.add(track)
            team.members.add(user)

    client.force_login(user)

    confirmation = _dashboard_cards(client, organizer)['Sessions requiring confirmation']
    assert confirmation['cta_url'] == f'{event.orga_urls.submissions}?state=accepted&manager_scope=1'
    response = client.get(confirmation['cta_url'])
    assert response.status_code == 200
    assert {submission.pk for submission in response.context['submissions']} == {accepted_a.pk}
    assert confirmation['count'] == len(response.context['submissions']) == 1
    assert BeautifulSoup(response.content, 'html.parser').select_one('input[name=manager_scope][value="1"]')
    ordinary = client.get(f'{event.orga_urls.submissions}?state=accepted')
    assert ordinary.status_code == 200
    assert {submission.pk for submission in ordinary.context['submissions']} == {accepted_a.pk, accepted_b.pk}

    def card_and_listing():
        card = _dashboard_cards(client, organizer)['Proposals requiring review']
        html = client.get(card['cta_url']).content.decode()
        listed = {
            title
            for title in ('Managed Track A Proposal', 'Assigned Track B Proposal', 'Unassigned Track B Proposal')
            if title in html
        }
        return card, listed

    card, listed = card_and_listing()
    assert card['cta_url'] == f'{event.orga_urls.reviews}?state=submitted&pending_reviews=1'
    assert card['count'] == len(listed) == 2
    assert listed == {'Managed Track A Proposal', 'Assigned Track B Proposal'}

    with scopes_disabled():
        phase.can_review = False
        phase.save()
    card, listed = card_and_listing()
    assert card['cta_url'] == f'{event.orga_urls.reviews}?state=submitted&pending_reviews=1'
    assert card['count'] == len(listed) == 1
    assert listed == {'Managed Track A Proposal'}

    with scopes_disabled():
        phase.is_active = False
        phase.save()
    card, listed = card_and_listing()
    assert card['cta_url'] == f'{event.orga_urls.submissions}?state=submitted&unreviewed=1'
    assert card['count'] == len(listed) == 1
    assert listed == {'Managed Track A Proposal'}


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL='https://testserver')
def test_unscheduled_card_disappears_after_placing_hidden_copied_wip_slot(
    organizer_client, organizer, event, team, user
):
    with scope(event=event):
        event.build_initial_data()
        team.can_change_submissions = True
        team.save()
        submission = Submission.objects.create(
            event=event,
            title='Unplaced confirmed session',
            state=SubmissionStates.CONFIRMED,
            submission_type=event.cfp.default_type,
            content_locale='en',
        )
        submission.update_talk_slots()
        assert event.wip_schedule.talks.filter(submission=submission, start__isnull=True).count() == 1
        event.release_schedule('v1', user=user, notify_speakers=False)
        copied = TalkSlot.objects.get(schedule=event.wip_schedule, submission=submission)
        assert copied.is_visible is False
        room = Room.objects.create(event=event, name='Main Hall')

    card = _dashboard_cards(organizer_client, organizer)['Unscheduled sessions']
    assert card['count'] == 1
    assert card['cta_url'] == str(event.orga_urls.schedule)

    with scope(event=event):
        # Use the same serializer as the schedule editor to place the copied slot.
        placed = TalkSlotSerializer().update(copied, {'room': room, 'start': event.date_from})
        assert placed.is_visible is False
        assert placed.start == event.date_from
        assert placed.room_id == room.pk

    assert 'Unscheduled sessions' not in _dashboard_cards(organizer_client, organizer)


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL='https://testserver')
def test_pending_email_action_excludes_future_scheduled_mail(organizer_client, organizer, event, team):
    now = timezone.now()
    with scopes_disabled():
        event.live = True
        event.save()
        team.can_change_submissions = True
        team.save()

        def queued_mail(**kwargs):
            return QueuedMail.objects.create(
                event=event,
                to='attendee@example.invalid',
                subject='Test queued email',
                text='Test body',
                **kwargs,
            )

        future = queued_mail(scheduled_at=now + timedelta(days=1))

    assert 'Pending emails' not in _dashboard_cards(organizer_client, organizer)

    with scopes_disabled():
        immediate = queued_mail()
        due = queued_mail(scheduled_at=now - timedelta(minutes=1))
        queued_mail(is_draft=True)
        queued_mail(is_system_notice=True)
        queued_mail(sent=now)

    pending = _dashboard_cards(organizer_client, organizer)['Pending emails']
    assert pending['count'] == 2
    assert pending['cta_url'] == str(event.orga_urls.outbox)

    with scopes_disabled():
        QueuedMail.objects.filter(pk__in=[immediate.pk, due.pk]).update(sent=now)
        future.refresh_from_db()
        assert future.sent is None
        assert future.scheduled_at > now

    assert 'Pending emails' not in _dashboard_cards(organizer_client, organizer)
