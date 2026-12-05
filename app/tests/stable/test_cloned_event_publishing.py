import datetime
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django_scopes import scopes_disabled

from eventyay.api.serializers.event import CloneEventSerializer
from eventyay.base.meetup import provision_meetup_event
from eventyay.base.models import Event, Organizer, Team
from eventyay.eventyay_common.forms.event import EventCommonSettingsForm


class ClonedEventPublishingModelTest(TestCase):
    def setUp(self):
        # Create per-test: Organizer holds a Redis-backed cache client in CI,
        # which setUpTestData would deep-copy and fail to pickle.
        self.organizer = Organizer.objects.create(name='Dummy', slug='dummy')

    def test_copy_data_from_resets_publishing_and_testmode(self):
        test_cases = [
            (
                'default_options',
                None,
            ),
            (
                'explicit_clone_settings',
                {
                    'clone_common_data': True,
                    'clone_settings': True,
                    'clone_talk_data': True,
                    'clone_ticketing_data': True,
                    'clone_payment_settings': True,
                },
            ),
            (
                'skipped_settings_existing_destination',
                {
                    'clone_common_data': False,
                    'clone_payment_settings': False,
                    'clone_talk_data': False,
                    'clone_ticketing_data': False,
                },
            ),
        ]
        for name, clone_options in test_cases:
            with self.subTest(case=name):
                event1 = Event.objects.create(
                    organizer=self.organizer,
                    name='Live Source Event',
                    slug=f'copy-src-{name}',
                    date_from=datetime.datetime(2026, 12, 26, 9, 0, 0, tzinfo=datetime.UTC),
                    live=True,
                    tickets_published=True,
                    talks_published=True,
                    testmode=True,
                    private_testmode=True,
                )
                event1.settings.set('private_testmode_tickets', True)
                event1.settings.set('private_testmode_talks', True)
                event1.settings.set('talks_testmode', True)

                event2 = Event.objects.create(
                    organizer=self.organizer,
                    name='Destination Event',
                    slug=f'copy-dst-{name}',
                    date_from=datetime.datetime(2026, 12, 27, 9, 0, 0, tzinfo=datetime.UTC),
                    live=True,
                    testmode=True,
                    private_testmode=True,
                )
                event2.settings.set('private_testmode_tickets', True)
                event2.settings.set('private_testmode_talks', True)
                event2.settings.set('talks_testmode', True)

                event2.copy_data_from(event1, clone_options=clone_options)

                event2.refresh_from_db()
                assert event2.live is False
                assert event2.tickets_published is False
                assert event2.talks_published is False
                assert event2.testmode is False
                assert event2.private_testmode is False
                assert event2.settings.get('private_testmode_tickets', as_type=bool) is False
                assert event2.settings.get('private_testmode_talks', as_type=bool) is False
                assert event2.settings.get('talks_testmode', as_type=bool) is False


@pytest.fixture
def clone_url(event):
    return reverse(
        'eventyay_common:event.clone',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_clone_view_post_success(organizer_client, event, clone_url, user, team):
    with scopes_disabled():
        event.live = True
        event.tickets_published = True
        event.talks_published = True
        event.testmode = True
        event.save()
        tr = event.tax_rules.create(rate=19, name='VAT')
        event.products.create(
            name='Early-bird ticket',
            default_price=Decimal('23.00'),
            tax_rule=tr,
        )

    payload = {
        'name_0': 'Cloned Event',
        'slug': 'cloned-event',
        'date_from_0': '2028-12-27',
        'date_from_1': '10:00:00',
        'date_to_0': '2028-12-28',
        'date_to_1': '18:00:00',
        'timezone': 'Europe/Berlin',
        'locale': 'en',
        'locales': ['en'],
        'clone_common_data': 'on',
        'clone_ticketing_data': 'on',
        'clone_settings': 'on',
        'clone_design_texts': 'on',
        'clone_email_settings': 'on',
        'clone_products': 'on',
        'clone_questions': 'on',
        'clone_checkin_lists': 'on',
        'clone_payment_settings': 'on',
    }

    response = organizer_client.post(clone_url, payload, follow=True)
    assert response.status_code == 200, response.content

    cloned_event = Event.objects.get(slug='cloned-event')

    assert str(cloned_event.name) == 'Cloned Event'
    assert cloned_event.organizer == event.organizer
    assert cloned_event.settings.timezone == 'Europe/Berlin'
    assert cloned_event.live is False
    assert cloned_event.tickets_published is False
    assert cloned_event.talks_published is False
    assert cloned_event.testmode is False
    assert cloned_event.private_testmode is False

    assert team.all_events or Team.objects.filter(limit_events=cloned_event, members=user).exists()

    with scopes_disabled():
        assert cloned_event.tax_rules.filter(rate=Decimal('19.00')).count() == 1
        assert cloned_event.products.filter(name='Early-bird ticket').count() == 1
        # Clone parses SplitDateTimeField in the source event timezone (middleware),
        # not the timezone field on the form. The stable event fixture is UTC.
        assert cloned_event.date_from == datetime.datetime(2028, 12, 27, 10, 0, tzinfo=datetime.UTC)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_clone_view_post_selective_clone(organizer_client, event, clone_url):
    with scopes_disabled():
        event.live = True
        event.tickets_published = True
        event.talks_published = True
        event.testmode = True
        event.save()
        tr = event.tax_rules.create(rate=19, name='VAT')
        event.products.create(
            name='Early-bird ticket',
            default_price=Decimal('23.00'),
            tax_rule=tr,
        )

    payload = {
        'name_0': 'Cloned Event 2',
        'slug': 'cloned-event-2',
        'date_from_0': '2028-12-27',
        'date_from_1': '10:00:00',
        'date_to_0': '2028-12-28',
        'date_to_1': '18:00:00',
        'timezone': 'UTC',
        'locale': 'en',
        'locales': ['en'],
        'clone_common_data': 'on',
        'clone_settings': 'on',
    }

    response = organizer_client.post(clone_url, payload, follow=True)
    assert response.status_code == 200, response.content

    cloned_event = Event.objects.get(slug='cloned-event-2')

    assert str(cloned_event.name) == 'Cloned Event 2'
    assert cloned_event.live is False
    assert cloned_event.tickets_published is False
    assert cloned_event.talks_published is False
    assert cloned_event.testmode is False
    assert cloned_event.private_testmode is False

    with scopes_disabled():
        assert cloned_event.tax_rules.count() == 0
        assert cloned_event.products.count() == 0


def _simulate_copy_data_from(self, other, clone_options=None):
    """Simulate copy_data_from copying testmode and publication state from source event."""
    self.testmode = other.testmode
    self.live = other.live
    self.tickets_published = other.tickets_published
    self.talks_published = other.talks_published
    self.private_testmode = other.private_testmode
    self.save()


@pytest.mark.django_db
def test_clone_event_serializer_preserves_explicit_testmode(event):
    with scopes_disabled():
        event.live = True
        event.tickets_published = True
        event.talks_published = True
        event.testmode = False
        event.save()

    data = {
        'name': {'en': 'API Cloned Event Testmode True'},
        'slug': 'api-clone-testmode-true',
        'date_from': '2028-12-27T10:00:00Z',
        'date_to': '2028-12-28T10:00:00Z',
        'currency': 'EUR',
        'locale': 'en',
        'locales': ['en'],
        'testmode': True,
    }
    with scopes_disabled(), patch.object(Event, 'copy_data_from', autospec=True, side_effect=_simulate_copy_data_from):
        request = SimpleNamespace(organizer=event.organizer)
        serializer = CloneEventSerializer(
            data=data,
            context={'request': request, 'organizer': event.organizer, 'event': event.slug},
        )
        assert serializer.is_valid(), serializer.errors
        cloned = serializer.save(organizer=event.organizer)
        cloned.refresh_from_db()

        assert cloned.testmode is True
        assert cloned.live is False
        assert cloned.tickets_published is False
        assert cloned.talks_published is False
        assert cloned.private_testmode is False


@pytest.mark.django_db
def test_clone_event_serializer_resets_testmode_when_omitted(event):
    with scopes_disabled():
        event.live = True
        event.tickets_published = True
        event.talks_published = True
        event.testmode = True
        event.save()

    data = {
        'name': {'en': 'API Cloned Event Testmode Omitted'},
        'slug': 'api-clone-testmode-omitted',
        'date_from': '2028-12-27T10:00:00Z',
        'date_to': '2028-12-28T10:00:00Z',
        'currency': 'EUR',
        'locale': 'en',
        'locales': ['en'],
    }
    with scopes_disabled(), patch.object(Event, 'copy_data_from', autospec=True, side_effect=_simulate_copy_data_from):
        request = SimpleNamespace(organizer=event.organizer)
        serializer = CloneEventSerializer(
            data=data,
            context={'request': request, 'organizer': event.organizer, 'event': event.slug},
        )
        assert serializer.is_valid(), serializer.errors
        cloned = serializer.save(organizer=event.organizer)
        cloned.refresh_from_db()

        assert cloned.testmode is False
        assert cloned.live is False
        assert cloned.tickets_published is False
        assert cloned.talks_published is False
        assert cloned.private_testmode is False


@pytest.mark.django_db
@scopes_disabled()
def test_cloned_meetup_preserves_draft_state_on_settings_save(organizer):
    now = timezone.now()
    event = Event.objects.create(
        organizer=organizer,
        name='Draft Cloned Meetup',
        slug='draft-cloned-meetup',
        date_from=now + timedelta(days=10),
        date_to=now + timedelta(days=10, hours=2),
        currency='USD',
        locale='en',
    )
    provision_meetup_event(event, is_private=False, is_clone=True)
    assert event.live is False
    assert event.tickets_published is False
    assert event.is_public is True

    form = EventCommonSettingsForm(obj=event)
    data = form.initial.copy()
    data['registration_limit'] = 40
    data.setdefault('timezone', 'UTC')
    data.setdefault('locale', 'en')
    data.setdefault('locales', ['en'])
    bound_form = EventCommonSettingsForm(data=data, obj=event)
    assert bound_form.is_valid(), bound_form.errors
    bound_form.save()

    event.refresh_from_db()
    assert event.live is False
    assert event.tickets_published is False
