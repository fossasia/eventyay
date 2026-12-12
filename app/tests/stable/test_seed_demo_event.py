import datetime as dt
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils.timezone import now
from django_scopes import scopes_disabled

from eventyay.base.demo_data.presets import DEMO_DOMAIN, SIZES
from eventyay.base.models import (
    Event,
    Order,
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


@pytest.mark.django_db
def test_seed_creates_complete_small_event():
    output = run_seed('--size', 'small')

    assert 'demo-small' in output
    with scopes_disabled():
        event = Event.objects.get(slug='demo-small')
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
        assert {SubmissionStates.SUBMITTED, SubmissionStates.CONFIRMED, SubmissionStates.REJECTED} <= states
        assert event.schedules.filter(version__isnull=False).exists()
        assert TalkSlot.objects.filter(schedule__event=event, room__isnull=False).exists()

        # All order states appear.
        statuses = set(Order.objects.filter(event=event).values_list('status', flat=True))
        assert {Order.STATUS_PAID, Order.STATUS_PENDING, Order.STATUS_CANCELED, Order.STATUS_EXPIRED} <= statuses


@pytest.mark.django_db
def test_seed_creates_only_undeliverable_addresses_and_no_mail():
    run_seed('--size', 'small')

    with scopes_disabled():
        event = Event.objects.get(slug='demo-small')
        assert not QueuedMail.objects.filter(event=event).exists()
        assert (
            not User.objects.exclude(email__endswith=f'@{DEMO_DOMAIN}')
            .exclude(email__endswith=f'.{DEMO_DOMAIN}')
            .exists()
        )
        buyer_emails = Order.objects.filter(event=event).values_list('email', flat=True)
        assert all(email.endswith(f'.{DEMO_DOMAIN}') for email in buyer_emails)


@pytest.mark.django_db
def test_seed_refuses_to_run_twice_without_reset():
    run_seed('--size', 'small')

    with pytest.raises(CommandError, match='--reset'):
        run_seed('--size', 'small')

    with scopes_disabled():
        assert Event.objects.filter(slug='demo-small').count() == 1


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
    with scopes_disabled():
        first_proposals = Submission.all_objects.filter(event__slug='demo-small').count()

    run_seed('--size', 'small', '--reset')

    with scopes_disabled():
        assert Event.objects.filter(slug='demo-small').count() == 1
        assert Submission.all_objects.filter(event__slug='demo-small').count() == first_proposals
        assert Event.objects.filter(pk=other_event.pk).exists()
        # Speakers of the replaced event were deleted with it, not duplicated.
        assert User.objects.filter(email__endswith='@demo-small.demo.example.org').count() == (SMALL.speakers)


@pytest.mark.django_db
def test_seed_same_seed_gives_same_data():
    run_seed('--size', 'small', '--seed', '7')
    with scopes_disabled():
        first = sorted(Submission.all_objects.filter(event__slug='demo-small').values_list('title', 'state'))

    run_seed('--size', 'small', '--seed', '7', '--reset')

    with scopes_disabled():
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
