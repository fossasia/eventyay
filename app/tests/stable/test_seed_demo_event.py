import datetime as dt
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from eventyay.base.demo_data.presets import DEMO_DOMAIN, SIZES
from eventyay.base.models import (
    Event,
    Order,
    OrderPayment,
    OrderPosition,
    Organizer,
    QueuedMail,
    SpeakerProfile,
    Submission,
    TalkSlot,
    User,
)
from eventyay.base.models.information import SpeakerInformation  # noqa: F401
from eventyay.base.models.submission import SubmissionStates


# The test database is created without migrations, only for models that are imported by then. Deleting a demo event
# (--reset) also touches the tables of this model, so it must be imported before the database is created.

SMALL = SIZES['small']


def run_seed(*args):
    out = StringIO()
    call_command('seed_demo_event', *args, stdout=out)
    return out.getvalue()


class TestSmallDemoEvent(TestCase):
    seed_args = ('--size', 'small')

    @classmethod
    def setUpTestData(cls) -> None:
        cls.output = run_seed(*cls.seed_args)
        cls.event = Event.objects.get(slug='demo-small')

    def test_seed_creates_complete_small_event(self):
        output = self.output

        assert 'demo-small' in output
        event = self.event
        with scope(event=event, organizer=event.organizer):
            assert event.organizer.slug == 'demo'
            assert Submission.all_objects.filter(event=event).count() == SMALL.proposals
            assert SpeakerProfile.objects.filter(event=event).count() == SMALL.speakers
            assert Order.objects.filter(event=event).count() == SMALL.orders
            assert OrderPosition.all.filter(order__event=event).count() >= SMALL.orders
            assert event.vouchers.count() == SMALL.vouchers
            assert event.products.count() > 0
            assert event.quotas.count() > 0

            # All proposal states appear, and confirmed sessions are placed in rooms of a released schedule.
            states = set(Submission.all_objects.filter(event=event).values_list('state', flat=True))
            assert {
                SubmissionStates.SUBMITTED,
                SubmissionStates.ACCEPTED,
                SubmissionStates.CONFIRMED,
                SubmissionStates.REJECTED,
                SubmissionStates.WITHDRAWN,
                SubmissionStates.CANCELED,
            } <= states
            assert event.talks_published

            # Sessions start at the event's start time, not at midnight.
            first_start = (
                TalkSlot.objects.filter(schedule__event=event, start__isnull=False).order_by('start').first().start
            )
            assert first_start == event.date_from
            assert event.schedules.filter(version__isnull=False).exists()
            assert TalkSlot.objects.filter(
                schedule__event=event, schedule__version__isnull=False, room__isnull=False, is_visible=True
            ).exists()
            assert event.tickets_published

            # Pending orders have not expired yet, expired orders have.
            assert all(
                order.expires > now() for order in Order.objects.filter(event=event, status=Order.STATUS_PENDING)
            )
            assert all(
                order.expires < now() for order in Order.objects.filter(event=event, status=Order.STATUS_EXPIRED)
            )

            # All order states appear.
            statuses = set(Order.objects.filter(event=event).values_list('status', flat=True))
            assert {Order.STATUS_PAID, Order.STATUS_PENDING, Order.STATUS_CANCELED, Order.STATUS_EXPIRED} <= statuses

    def test_seed_creates_only_undeliverable_addresses_and_no_mail(self):
        event = self.event
        with scope(event=event, organizer=event.organizer):
            assert not QueuedMail.objects.filter(event=event).exists()
            assert (
                not User.objects.exclude(email__endswith=f'@{DEMO_DOMAIN}')
                .exclude(email__endswith=f'.{DEMO_DOMAIN}')
                .exists()
            )
            buyer_emails = Order.objects.filter(event=event).values_list('email', flat=True)
            assert all(email.endswith(f'.{DEMO_DOMAIN}') for email in buyer_emails)

    def test_seed_refuses_to_run_twice_without_reset(self):
        with pytest.raises(CommandError, match='--reset'):
            run_seed(*self.seed_args)

        assert Event.objects.filter(slug='demo-small').count() == 1

    def test_seed_orders_have_unique_position_ids_and_consistent_payments(self):
        event = self.event
        with scope(event=event, organizer=event.organizer):
            for order in Order.objects.filter(event=event).prefetch_related('all_positions'):
                ids = [position.positionid for position in order.all_positions.all()]
                assert sorted(ids) == list(range(1, len(ids) + 1))
            refunded_payments = OrderPayment.objects.filter(
                order__event=event, state=OrderPayment.PAYMENT_STATE_REFUNDED
            )
            for payment in refunded_payments:
                assert payment.refunds.exists()

    def test_seed_reset_keeps_demo_speaker_used_in_another_event(self):
        other_organizer = Organizer.objects.create(name='Real Organizer', slug='real')
        with scopes_disabled():
            other_event = Event.objects.create(
                organizer=other_organizer,
                name='Real Event',
                slug='real-event',
                date_from=now() + dt.timedelta(days=100),
            )
            speaker = User.objects.get(email='speaker-1@demo-small.demo.example.org')
        with scope(event=other_event, organizer=other_organizer):
            SpeakerProfile.objects.create(user=speaker, event=other_event)

        run_seed(*self.seed_args, '--reset')

        with scope(event=other_event, organizer=other_organizer):
            assert SpeakerProfile.objects.filter(user=speaker, event=other_event).exists()


@pytest.mark.django_db
def test_seed_reset_replaces_demo_event_and_keeps_other_events():
    other_organizer = Organizer.objects.create(name='Real Organizer', slug='real')
    with scopes_disabled():
        other_event = Event.objects.create(
            organizer=other_organizer,
            name='Real Event',
            slug='real-event',
            date_from=now() + dt.timedelta(days=100),
        )
    run_seed('--size', 'small')
    first_event = Event.objects.get(slug='demo-small')
    with scope(event=first_event, organizer=first_event.organizer):
        first_proposals = Submission.all_objects.filter(event__slug='demo-small').count()
        first_event_id = first_event.pk

    run_seed('--size', 'small', '--reset')

    with scopes_disabled():
        assert Event.objects.filter(slug='demo-small').count() == 1
        # A new event replaced the old one, and the old event's data is gone.
        new_event = Event.objects.get(slug='demo-small')
        assert new_event.pk != first_event_id
    with scope(event=first_event, organizer=first_event.organizer):
        assert not Submission.all_objects.filter(event_id=first_event_id).exists()
        assert not Order.objects.filter(event_id=first_event_id).exists()
    with scope(event=new_event, organizer=new_event.organizer):
        assert Submission.all_objects.filter(event=new_event).count() == first_proposals
    assert Event.objects.filter(pk=other_event.pk).exists()
    # Speakers of the replaced event were deleted with it, not duplicated.
    assert User.objects.filter(email__endswith='@demo-small.demo.example.org').count() == (SMALL.speakers)


@pytest.mark.django_db
def test_seed_same_seed_gives_same_data():
    run_seed('--size', 'small', '--seed', '7')
    event = Event.objects.get(slug='demo-small')
    with scope(event=event, organizer=event.organizer):
        first = sorted(Submission.all_objects.filter(event__slug='demo-small').values_list('title', 'state'))

    run_seed('--size', 'small', '--seed', '7', '--reset')

    event = Event.objects.get(slug='demo-small')
    with scope(event=event, organizer=event.organizer):
        second = sorted(Submission.all_objects.filter(event__slug='demo-small').values_list('title', 'state'))
    assert first == second


@pytest.mark.django_db
def test_seed_refuses_in_production(settings):
    settings.IS_PRODUCTION = True

    with pytest.raises(CommandError, match='production'):
        run_seed('--size', 'small')

    with scopes_disabled():
        assert not Event.objects.filter(slug='demo-small').exists()


@pytest.mark.django_db
def test_seed_rejects_slug_without_demo_prefix():
    with pytest.raises(CommandError, match='demo-'):
        run_seed('--size', 'small', '--slug', 'my-real-event')

    with scopes_disabled():
        assert not Event.objects.filter(slug='my-real-event').exists()


@pytest.mark.django_db
def test_seed_rejects_slug_that_urls_cannot_match():
    with pytest.raises(CommandError, match='cannot be used'):
        run_seed('--size', 'small', '--slug', 'demo-bad/name')

    with scopes_disabled():
        assert not Event.objects.filter(slug='demo-bad/name').exists()
