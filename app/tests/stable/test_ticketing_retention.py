import time
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import RequestFactory
from django.urls import resolve, reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.meetup import EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE
from eventyay.base.models import EventAnonymizationRun, EventDataRetention, Order, Team, User
from eventyay.base.models.auth import StaffSession
from eventyay.base.services.event_anonymization import (
    anonymize_event,
    clear_anonymization_run_active,
    recover_stalled_anonymization_runs,
)
from eventyay.base.services.organizer_creation import create_core_team
from eventyay.base.services.ticketing_retention import process_retention, retention_dates, schedule_retention
from eventyay.base.settings import GlobalSettingsObject
from eventyay.base.signals import ticketing_data_restored
from eventyay.control.navigation import get_event_navigation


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


def test_sends_reminders_and_anonymizes_only_when_due(
    policy, owner, mailoutbox, mocker, django_capture_on_commit_callbacks
):
    event = policy.event
    clock = mocker.patch('eventyay.base.services.ticketing_retention.now')
    anonymization_clock = mocker.patch('eventyay.base.services.event_anonymization.now')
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
    with django_capture_on_commit_callbacks(execute=True):
        process_retention(event.pk)
        process_retention(event.pk)
    assert len(mailoutbox) == 1
    assert mailoutbox[0].bcc == [owner.email]
    assert '1 orders' in mailoutbox[0].body
    assert '/invoice-downloads/' in mailoutbox[0].body
    assert '/data-retention/#postpone' in mailoutbox[0].body

    clock.return_value = due - timedelta(hours=24)
    with django_capture_on_commit_callbacks(execute=True):
        process_retention(event.pk)
        process_retention(event.pk)
    with scope(event=event, organizer=event.organizer):
        assert not EventAnonymizationRun.objects.filter(event=event).exists()
        order.refresh_from_db()
        assert not order.is_anonymized
    assert len(mailoutbox) == 2
    assert 'Final reminder' in mailoutbox[1].subject

    clock.return_value = due
    anonymization_clock.return_value = due
    with django_capture_on_commit_callbacks(execute=True):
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


def test_reminder_is_queued_on_commit_and_a_send_failure_can_retry(policy, mocker, django_capture_on_commit_callbacks):
    event = policy.event
    GlobalSettingsObject().settings.set('ticketing_retention_warning_days', 7)
    _, due = retention_dates(event, policy)
    clock = mocker.patch('eventyay.base.services.ticketing_retention.now', return_value=due - timedelta(days=14))
    send = mocker.patch('eventyay.base.services.ticketing_retention.send_retention_warning')
    with django_capture_on_commit_callbacks(execute=True):
        process_retention(event.pk)
    send.assert_not_called()

    clock.return_value = due - timedelta(days=7)
    with django_capture_on_commit_callbacks(execute=True):
        with transaction.atomic():
            process_retention(event.pk)
            transaction.set_rollback(True)
    send.assert_not_called()

    send.side_effect = OSError('SMTP unavailable')
    with pytest.raises(OSError, match='SMTP unavailable'):
        with django_capture_on_commit_callbacks(execute=True):
            process_retention(event.pk)
            send.assert_not_called()
    send.assert_called_once_with(event, due, final=False)
    with scope(event=event):
        policy.refresh_from_db()
        assert policy.warning_for is None

    send.reset_mock(side_effect=True)
    with django_capture_on_commit_callbacks(execute=True):
        process_retention(event.pk)
    send.assert_called_once_with(event, due, final=False)
    with scope(event=event):
        policy.refresh_from_db()
        assert policy.warning_for == due


@pytest.mark.parametrize('completion', [False, True])
def test_email_claim_recovers_after_worker_loss(policy, mocker, django_capture_on_commit_callbacks, completion):
    event = policy.event
    with scope(event=event):
        _, due = retention_dates(event, policy)
        if completion:
            EventAnonymizationRun.objects.create(
                event=event,
                trigger=EventAnonymizationRun.Trigger.AUTOMATIC,
                status=EventAnonymizationRun.Status.COMPLETED,
            )
    marker = 'completion_sent' if completion else 'warning_for'
    send_name = 'send_retention_completion' if completion else 'send_retention_warning'
    send = mocker.patch(f'eventyay.base.services.ticketing_retention.{send_name}')
    current = due if completion else due - timedelta(days=7)
    clock = mocker.patch('eventyay.base.services.ticketing_retention.now', return_value=current)

    # The database claim is committed, but the worker exits before running its callback.
    with django_capture_on_commit_callbacks(execute=False) as abandoned:
        process_retention(event.pk)
    assert len(abandoned) == 1
    with scope(event=event):
        policy.refresh_from_db()
        claim_until = policy.email_claimed_until
        assert claim_until > current
        assert getattr(policy, marker) is None
        assert policy.enabled

    with django_capture_on_commit_callbacks(execute=True):
        process_retention(event.pk)
    send.assert_not_called()

    clock.return_value = claim_until
    with django_capture_on_commit_callbacks(execute=True):
        process_retention(event.pk)
    abandoned[0]()
    send.assert_called_once()
    with scope(event=event):
        policy.refresh_from_db()
        assert policy.email_claimed_until is None
        assert getattr(policy, marker) == (claim_until if completion else due)
        assert policy.enabled is not completion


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


def test_automatic_retention_can_be_shorter_than_manual_minimum(policy, mocker):
    GlobalSettingsObject().settings.set('ticketing_retention_manual_min_days', 90)
    event = policy.event
    with scope(event=event, organizer=event.organizer):
        policy.days = 30
        policy.save(update_fields=['days'])
        _, due = retention_dates(event, policy)
        order = Order.objects.create(event=event, code='SHORT', email='buyer@example.org', total=0, expires=now())
    mocker.patch('eventyay.base.services.ticketing_retention.now', return_value=due)
    mocker.patch('eventyay.base.services.event_anonymization.now', return_value=due)
    process_retention(event.pk)
    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
        run = EventAnonymizationRun.objects.get(event=event)
    assert order.is_anonymized
    assert run.status == run.Status.COMPLETED


def test_automatic_run_rechecks_deadline_after_event_end_moves(policy):
    event = policy.event
    with scope(event=event, organizer=event.organizer):
        policy.days = 30
        policy.save(update_fields=['days'])
        order = Order.objects.create(event=event, code='RACE1', email='buyer@example.org', total=0, expires=now())
        run = EventAnonymizationRun.objects.create(event=event, trigger=EventAnonymizationRun.Trigger.AUTOMATIC)
        event.date_to = now() - timedelta(days=10)
        event.save(update_fields=['date_to'])

    result = anonymize_event.apply(
        args=(event.pk, EventAnonymizationRun.Trigger.AUTOMATIC), kwargs={'run_id': run.pk}, throw=False
    )
    assert result.failed()
    assert isinstance(result.result, ValidationError)
    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
    assert not order.is_anonymized


def test_failed_manual_run_disables_automatic_policy(policy, mocker):
    event = policy.event
    with scope(event=event):
        run = EventAnonymizationRun.objects.create(
            event=event, trigger=EventAnonymizationRun.Trigger.MANUAL, status=EventAnonymizationRun.Status.FAILED
        )
    process_retention(event.pk)

    with scope(event=event):
        policy.refresh_from_db()
        run.refresh_from_db()
    assert not policy.enabled
    assert run.status == run.Status.FAILED

    cache.clear()
    delay = mocker.patch.object(process_retention, 'delay')
    schedule_retention(None)
    delay.assert_not_called()


@pytest.mark.parametrize(
    ('status', 'last_order_id', 'editable'),
    [
        (EventAnonymizationRun.Status.FAILED, 0, True),
        (EventAnonymizationRun.Status.RUNNING, 0, True),
        (EventAnonymizationRun.Status.FAILED, 42, False),
        (EventAnonymizationRun.Status.COMPLETED, 0, False),
    ],
)
def test_retention_settings_after_deadline_moves(policy, client, owner, status, last_order_id, editable):
    event = policy.event
    login(client, owner)
    with scope(event=event):
        run = EventAnonymizationRun.objects.create(
            event=event, trigger=EventAnonymizationRun.Trigger.AUTOMATIC, status=status, last_order_id=last_order_id
        )
        EventAnonymizationRun.objects.filter(pk=run.pk).update(started=now() - timedelta(hours=1))

    url = settings_url(event)
    response = client.get(url)
    assert response.context['policy_locked'] is not editable
    assert response.context['can_postpone'] is editable
    assert ('name="action" value="save"' in response.content.decode()) is editable
    assert client.post(url, {'action': 'save', 'days': policy.days}).status_code == 302

    with scope(event=event):
        policy.refresh_from_db()
        assert policy.enabled is not editable
        assert EventAnonymizationRun.objects.filter(pk=run.pk).exists() is not editable


def test_queued_resume_does_nothing_if_retention_edit_removes_run(
    policy, client, owner, mocker, django_capture_on_commit_callbacks
):
    event = policy.event
    login(client, owner)
    queue = mocker.patch.object(anonymize_event, 'apply_async')
    with scope(event=event):
        run = EventAnonymizationRun.objects.create(
            event=event, trigger=EventAnonymizationRun.Trigger.AUTOMATIC, status=EventAnonymizationRun.Status.FAILED
        )
        order = Order.objects.create(event=event, code='STALE', email='buyer@example.org', total=0, expires=now())

    resume_url = reverse('control:event.anonymize', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    with django_capture_on_commit_callbacks(execute=True):
        assert client.post(resume_url, {'name': event.name, 'invoices_downloaded': 'on'}).status_code == 302
    queue.assert_called_once_with(
        args=(event.pk, EventAnonymizationRun.Trigger.AUTOMATIC, owner.pk),
        kwargs={'run_id': run.pk},
    )
    clear_anonymization_run_active(run.pk)
    with scope(event=event):
        EventAnonymizationRun.objects.filter(pk=run.pk).update(started=now() - timedelta(hours=1))
    assert client.post(settings_url(event), {'action': 'save', 'days': policy.days}).status_code == 302

    assert anonymize_event.apply(**queue.call_args.kwargs, throw=True).get() is None
    with scope(event=event):
        order.refresh_from_db()
        assert not order.is_anonymized
        assert not EventAnonymizationRun.objects.filter(event=event).exists()


def test_only_retention_scheduler_reclaims_stalled_automatic_run_when_due(policy, mocker):
    event = policy.event
    with scope(event=event):
        run = EventAnonymizationRun.objects.create(event=event, trigger=EventAnonymizationRun.Trigger.AUTOMATIC)
        EventAnonymizationRun.objects.filter(pk=run.pk).update(started=now() - timedelta(hours=1))
        _, due = retention_dates(event, policy)

    cache.clear()
    recover = mocker.patch.object(anonymize_event, 'apply_async')
    recover_stalled_anonymization_runs(None)
    recover.assert_not_called()

    apply = mocker.patch.object(anonymize_event, 'apply')
    clock = mocker.patch('eventyay.base.services.ticketing_retention.now', return_value=due - timedelta(days=2))
    process_retention(event.pk)
    apply.assert_not_called()

    clock.return_value = due
    try:
        process_retention(event.pk)
        process_retention(event.pk)
    finally:
        clear_anonymization_run_active(run.pk)
    apply.assert_called_once_with(
        args=(event.pk, EventAnonymizationRun.Trigger.AUTOMATIC), kwargs={'run_id': run.pk}, throw=False
    )


def test_scheduler_enqueues_enabled_policies(policy, mocker):
    # The hourly job remembers its last success in the cache, which outlives a test run.
    cache.clear()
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
    assert policy.postponed_days == 5


def test_changing_retention_period_does_not_restore_postponement_budget(policy, client, owner):
    GlobalSettingsObject().settings.set('ticketing_retention_postpone_cap_days', 5)
    event = policy.event
    login(client, owner)
    url = settings_url(event)
    assert client.post(url, {'action': 'postpone', 'days': 5}).status_code == 302
    assert client.post(url, {'action': 'save', 'enabled': 'on', 'days': 90}).status_code == 302
    response = client.get(url)
    assert not response.context['can_postpone']
    assert response.context['remaining_days'] == 0
    with scope(event=event, organizer=event.organizer):
        policy.refresh_from_db()
    assert policy.days == 90
    assert policy.postponed_days == 5


def test_retention_is_not_in_the_ticket_settings_navigation(event, owner):
    event.settings.set(EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE)
    request = RequestFactory().get(settings_url(event))
    request.event = event
    request.user = owner
    request.eventpermset = {'can_change_event_settings'}
    request.resolver_match = resolve(settings_url(event))
    with scope(event=event, organizer=event.organizer):
        labels = [str(item['label']) for item in get_event_navigation(request)]
    assert 'Data retention' not in labels


@pytest.mark.parametrize('event_type', [None, MEETUP_EVENT_TYPE])
def test_core_team_finds_retention_in_the_danger_zone(event, owner, client, event_type):
    if event_type is not None:
        event.settings.set(EVENT_TYPE_SETTING, event_type)
    login(client, owner)
    page = client.get(f'/common/event/{event.organizer.slug}/{event.slug}/settings/').content.decode()
    assert settings_url(event) in page and 'Automatic anonymization' in page
    other = User.objects.create_user('no-core@example.com', 'x')
    login(client, other)
    assert (
        settings_url(event)
        not in client.get(f'/common/event/{event.organizer.slug}/{event.slug}/settings/').content.decode()
    )


def test_restore_disables_automatic_anonymization(policy):
    event = policy.event
    with scope(event=event, organizer=event.organizer):
        run = EventAnonymizationRun.objects.create(event=event)
        policy.postponed_days = 4
        policy.save(update_fields=['postponed_days'])
        ticketing_data_restored.send(sender=event, run=run)
        policy.refresh_from_db()
    assert not policy.enabled
    assert policy.postponed_days == 0


def test_active_staff_session_can_open_data_retention_page(client, event):
    staff = User.objects.create_user('retention-staff@example.com', is_staff=True)
    url = f'/control/event/{event.organizer.slug}/{event.slug}/settings/data-retention/'

    login(client, staff)
    assert client.get(url).status_code == 403

    StaffSession.objects.create(user=staff, session_key=client.session.session_key)
    response = client.get(
        reverse('control:event.anonymize', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    )
    assert response.status_code == 200
    assert url in response.content.decode()
    assert client.get(url).status_code == 200
