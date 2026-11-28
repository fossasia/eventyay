import time
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import EventAnonymizationRun, EventDataRetention, Order, Team, User
from eventyay.base.services.organizer_creation import create_core_team
from eventyay.base.services.ticketing_retention import process_retention, retention_dates, schedule_retention
from eventyay.base.settings import GlobalSettingsObject
from eventyay.base.signals import ticketing_data_restored


pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def site_url(settings):
    settings.SITE_URL = 'https://testserver'


@pytest.fixture
def policy(event):
    event.date_from = event.date_to = now() - timedelta(days=45)
    event.save()
    with scope(event=event, organizer=event.organizer):
        return EventDataRetention.objects.create(event=event, enabled=True, days=60)


@pytest.fixture
def owner(organizer):
    user = User.objects.create_user('retention-owner@example.com')
    create_core_team(organizer, user)
    return user


def login(client, user):
    client.force_login(user)
    session = client.session
    session['eventyay_auth_login_time'] = time.time()
    session.save()


def settings_url(event):
    return reverse('control:event.retention', kwargs={'organizer': event.organizer.slug, 'event': event.slug})


def test_sends_reminders_and_anonymizes_only_when_due(policy, owner, mailoutbox, mocker):
    event = policy.event
    clock = mocker.patch('eventyay.base.services.ticketing_retention.now')
    with scope(event=event, organizer=event.organizer):
        _, due = retention_dates(event, policy)
        order = Order.objects.create(event=event, code='AAAAA', email='buyer@example.org', total=0, expires=now())
        other = User.objects.create_user('non-core@example.com')
        team = Team.objects.create(organizer=event.organizer, all_events=True, can_change_event_settings=True)
        team.members.add(other)

    clock.return_value = due - timedelta(days=15)
    process_retention(event.pk)
    assert not mailoutbox

    clock.return_value = due - timedelta(days=14)
    process_retention(event.pk)
    process_retention(event.pk)
    assert len(mailoutbox) == 1
    assert mailoutbox[0].bcc == [owner.email]
    assert '1 orders' in mailoutbox[0].body
    assert '/invoice-downloads/' in mailoutbox[0].body
    assert '/data-retention/#postpone' in mailoutbox[0].body

    clock.return_value = due - timedelta(hours=24)
    process_retention(event.pk)
    process_retention(event.pk)
    with scope(event=event, organizer=event.organizer):
        assert not EventAnonymizationRun.objects.filter(event=event).exists()
        order.refresh_from_db()
        assert not order.is_anonymized
    assert len(mailoutbox) == 2
    assert 'Final reminder' in mailoutbox[1].subject

    clock.return_value = due
    process_retention(event.pk)
    process_retention(event.pk)
    with scope(event=event, organizer=event.organizer):
        run = EventAnonymizationRun.objects.get(event=event)
        order.refresh_from_db()
        policy.refresh_from_db()
    assert run.trigger == run.Trigger.AUTOMATIC and run.status == run.Status.COMPLETED
    assert order.is_anonymized
    assert policy.completion_sent == due
    assert not policy.enabled
    assert len(mailoutbox) == 3
    assert 'complete' in mailoutbox[2].subject


def test_schedule_recalculates_after_last_subevent_changes(policy, mocker, mailoutbox, owner):
    event = policy.event
    event.has_subevents = True
    event.save()
    with scope(event=event, organizer=event.organizer):
        subevent = event.subevents.create(name='Last session', date_from=event.date_to + timedelta(days=2))
        _, old_due = retention_dates(event, policy)
        subevent.date_to += timedelta(days=20)
        subevent.save()
        _, new_due = retention_dates(event, policy)
    assert new_due == old_due + timedelta(days=20)
    mocker.patch('eventyay.base.services.ticketing_retention.now', return_value=old_due)
    process_retention(event.pk)
    with scope(event=event, organizer=event.organizer):
        assert not EventAnonymizationRun.objects.filter(event=event).exists()
    assert not mailoutbox


def test_scheduler_enqueues_enabled_policies(policy, mocker):
    delay = mocker.patch.object(process_retention, 'delay')
    schedule_retention(None)
    delay.assert_called_once_with(policy.event_id)


def test_settings_requires_core_team(client, event):
    other = User.objects.create_user('helper@example.com')
    team = Team.objects.create(organizer=event.organizer, all_events=True, can_change_event_settings=True)
    team.members.add(other)
    login(client, other)
    url = settings_url(event)
    assert client.get(url).status_code == 403
    assert client.post(url, {'action': 'save', 'enabled': 'on', 'days': 30}).status_code == 403


def test_settings_rejects_unsupported_periods(client, event, owner):
    login(client, owner)
    url = settings_url(event)
    assert client.get(url).status_code == 200
    assert client.post(url, {'action': 'save', 'enabled': 'on', 'days': 42}).context['form'].errors
    assert client.post(url, {'action': 'save', 'enabled': 'on', 'days': 30}).status_code == 302
    with scope(event=event, organizer=event.organizer):
        policy = EventDataRetention.objects.get(event=event)
    assert policy.enabled and policy.days == 30


def test_postponement_is_capped_across_requests(policy, client, owner):
    GlobalSettingsObject().settings.set('ticketing_retention_postpone_cap_days', 5)
    event = policy.event
    login(client, owner)
    url = settings_url(event)
    with scope(event=event, organizer=event.organizer):
        base, _ = retention_dates(event, policy)
    assert client.post(url, {'action': 'postpone', 'days': 3}).status_code == 302
    response = client.post(url, {'action': 'postpone', 'days': 3})
    assert response.context['postpone_form'].errors
    assert client.post(url, {'action': 'postpone', 'days': 2}).status_code == 302
    assert not client.get(url).context['can_postpone']
    with scope(event=event, organizer=event.organizer):
        policy.refresh_from_db()
    assert policy.postponed_until == base + timedelta(days=5)


def test_restore_disables_automatic_anonymization(policy):
    event = policy.event
    with scope(event=event, organizer=event.organizer):
        run = EventAnonymizationRun.objects.create(event=event)
        ticketing_data_restored.send(sender=event, run=run)
        policy.refresh_from_db()
    assert not policy.enabled
