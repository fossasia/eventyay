import time
from datetime import timedelta

import pytest
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled
from kombu.exceptions import OperationalError as BrokerOperationalError

from eventyay.base.models import EventAnonymizationRun, Order, Team, User
from eventyay.base.models.auth import StaffSession
from eventyay.base.services.organizer_creation import create_core_team
from eventyay.base.settings import GlobalSettingsObject


pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def site_url(settings):
    settings.SITE_URL = 'https://testserver'


@pytest.fixture
def owner(organizer):
    user = User.objects.create_user('owner@example.com', 'owner')
    create_core_team(organizer, user)
    return user


@pytest.fixture
def helper(organizer):
    user = User.objects.create_user('helper@example.com', 'helper')
    team = Team.objects.create(organizer=organizer, name='Helpers', all_events=True, can_change_event_settings=True)
    team.members.add(user)
    return user


@pytest.fixture
def ended_event(event):
    event.date_from = event.date_to = now() - timedelta(days=30)
    event.live = False
    event.save()
    return event


def open_session(client, user):
    client.force_login(user)
    session = client.session
    session['eventyay_auth_login_time'] = int(time.time())
    session.save()


def runs(event):
    with scopes_disabled():
        return list(EventAnonymizationRun.objects.filter(event=event))


def url(event, name='anonymize'):
    return f'/control/event/{event.organizer.slug}/{event.slug}/{name}/'


def valid_post(event, **overrides):
    return {'invoices_downloaded': 'on', 'name': str(event.name), **overrides}


def make_order(event, code='AAAAA'):
    with scope(event=event, organizer=event.organizer):
        return Order.objects.create(event=event, code=code, email='buyer@example.org', total=0, expires=now())


def test_non_core_team_member_cannot_open_or_post(client, helper, ended_event):
    open_session(client, helper)
    assert client.get(url(ended_event)).status_code == 403
    assert client.post(url(ended_event), valid_post(ended_event)).status_code == 403
    assert not runs(ended_event)


def test_core_team_member_sees_the_summary(client, owner, ended_event):
    make_order(ended_event)
    open_session(client, owner)
    response = client.get(url(ended_event))
    content = response.content.decode()
    assert response.status_code == 200
    assert '1 order' in content and 'Tax law' in content and 'invoices' in content


def test_blocked_before_the_minimum_days(client, owner, event):
    event.date_from = event.date_to = now() - timedelta(days=3)
    event.save()
    open_session(client, owner)
    assert 'can be anonymized from' in client.get(url(event)).content.decode()
    client.post(url(event), valid_post(event))
    assert not runs(event)


def test_minimum_days_follow_the_admin_setting(client, owner, event):
    event.date_from = event.date_to = now() - timedelta(days=3)
    event.save()
    GlobalSettingsObject().settings.set('ticketing_retention_manual_min_days', 2)
    open_session(client, owner)
    assert 'can be anonymized from' not in client.get(url(event)).content.decode()


@pytest.mark.parametrize('overrides', [{'name': 'Wrong name'}, {'invoices_downloaded': ''}])
def test_wrong_name_or_missing_invoice_confirmation_is_rejected(client, owner, ended_event, overrides, mocker):
    start = mocker.patch('eventyay.control.views.event.anonymize_event.apply_async')
    open_session(client, owner)
    response = client.post(url(ended_event), valid_post(ended_event, **overrides))
    assert response.status_code == 200
    start.assert_not_called()
    assert not runs(ended_event)


def test_valid_request_starts_the_run_after_commit(
    client, owner, ended_event, mocker, django_capture_on_commit_callbacks
):
    start = mocker.patch('eventyay.control.views.event.anonymize_event.apply_async')
    open_session(client, owner)
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(url(ended_event), valid_post(ended_event))
        start.assert_not_called()
    assert response.status_code == 302
    [run] = runs(ended_event)
    start.assert_called_once_with(args=(ended_event.pk, 'manual', owner.pk), kwargs={'run_id': run.pk})
    assert run.status == run.Status.RUNNING and run.requested_by == owner
    assert ended_event.logentry_set.filter(
        action_type='eventyay.event.ticketing_data.anonymization.requested', user=owner
    ).exists()
    assert 'Anonymization is running' in client.get(url(ended_event)).content.decode()


def test_second_request_is_refused_while_running_or_done(
    client, owner, ended_event, mocker, django_capture_on_commit_callbacks
):
    start = mocker.patch('eventyay.control.views.event.anonymize_event.apply_async')
    with scope(event=ended_event, organizer=ended_event.organizer):
        EventAnonymizationRun.objects.create(event=ended_event, trigger='manual')
    open_session(client, owner)
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(url(ended_event), valid_post(ended_event))
    assert response.status_code == 302
    start.assert_not_called()


def test_request_that_lost_the_race_does_not_queue_a_second_task(
    client, owner, ended_event, mocker, django_capture_on_commit_callbacks
):
    """The page check passed, but another request created the run before this one got the event lock."""
    start = mocker.patch('eventyay.control.views.event.anonymize_event.apply_async')
    mocker.patch(
        'eventyay.control.views.event.EventAnonymize.run', new_callable=mocker.PropertyMock, return_value=None
    )
    with scope(event=ended_event, organizer=ended_event.organizer):
        EventAnonymizationRun.objects.create(event=ended_event, trigger='manual')
    open_session(client, owner)
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(url(ended_event), valid_post(ended_event))
    assert response.status_code == 302
    start.assert_not_called()
    with scope(event=ended_event, organizer=ended_event.organizer):
        assert not ended_event.logentry_set.filter(
            action_type='eventyay.event.ticketing_data.anonymization.requested'
        ).exists()


def test_run_can_be_resumed_when_the_broker_is_down(
    client, owner, ended_event, mocker, django_capture_on_commit_callbacks
):
    mocker.patch(
        'eventyay.control.views.event.anonymize_event.apply_async', side_effect=BrokerOperationalError('down')
    )
    open_session(client, owner)
    with django_capture_on_commit_callbacks(execute=True):
        client.post(url(ended_event), valid_post(ended_event))
    [run] = runs(ended_event)
    assert run.status == run.Status.FAILED and run.error == 'QueueUnavailable'
    assert 'Resume anonymization' in client.get(url(ended_event)).content.decode()


def test_failed_run_can_be_resumed(client, owner, ended_event, mocker, django_capture_on_commit_callbacks):
    start = mocker.patch('eventyay.control.views.event.anonymize_event.apply_async')
    with scope(event=ended_event, organizer=ended_event.organizer):
        EventAnonymizationRun.objects.create(
            event=ended_event, trigger='manual', status='failed', error='OperationalError', finished=now()
        )
    open_session(client, owner)
    with django_capture_on_commit_callbacks(execute=True):
        client.post(url(ended_event), valid_post(ended_event))
    start.assert_called_once()
    [run] = runs(ended_event)
    assert run.status == run.Status.RUNNING and not run.error and run.finished is None


def test_end_to_end_anonymizes_orders(client, owner, ended_event, django_capture_on_commit_callbacks):
    order = make_order(ended_event)
    open_session(client, owner)
    with django_capture_on_commit_callbacks(execute=True):
        client.post(url(ended_event), valid_post(ended_event))
    with scope(event=ended_event, organizer=ended_event.organizer):
        order.refresh_from_db()
        assert order.is_anonymized and order.email.endswith('@eventyay.invalid')
        assert EventAnonymizationRun.objects.get(event=ended_event).status == 'completed'
    assert 'was anonymized on' in client.get(url(ended_event)).content.decode()


def test_danger_zone_card_is_only_shown_to_the_core_team(client, owner, helper, ended_event):
    page = f'/common/event/{ended_event.organizer.slug}/{ended_event.slug}/settings/'
    open_session(client, owner)
    assert url(ended_event) in client.get(page).content.decode()
    open_session(client, helper)
    assert url(ended_event) not in client.get(page).content.decode()


def test_active_staff_session_can_see_card_and_open_anonymize_view(client, ended_event):
    staff = User.objects.create_user('staff@example.com', 'staff', is_staff=True)
    page = f'/common/event/{ended_event.organizer.slug}/{ended_event.slug}/settings/'
    open_session(client, staff)
    assert url(ended_event) not in client.get(page).content.decode()
    assert client.get(url(ended_event)).status_code == 403

    StaffSession.objects.create(user=staff, session_key=client.session.session_key)
    assert url(ended_event) in client.get(page).content.decode()
    assert client.get(url(ended_event)).status_code == 200


def test_old_login_must_reauthenticate(client, owner, ended_event):
    client.force_login(owner)
    session = client.session
    session['eventyay_auth_login_time'] = int(time.time()) - 7200
    session.save()
    response = client.get(url(ended_event))
    assert response.status_code == 302 and '/reauth/' in response['Location']


def test_stalled_running_run_without_live_task_can_be_resumed(
    client, owner, ended_event, mocker, django_capture_on_commit_callbacks
):
    from django.core.cache import cache

    from eventyay.base.services.event_anonymization import clear_anonymization_run_active

    cache.clear()
    start = mocker.patch('eventyay.control.views.event.anonymize_event.apply_async')
    with scope(event=ended_event, organizer=ended_event.organizer):
        run = EventAnonymizationRun.objects.create(event=ended_event, trigger='manual', status='running')
        EventAnonymizationRun.objects.filter(pk=run.pk).update(started=now() - timedelta(minutes=5))
    clear_anonymization_run_active(run.pk)

    open_session(client, owner)
    assert 'Resume anonymization' in client.get(url(ended_event)).content.decode()
    with django_capture_on_commit_callbacks(execute=True):
        client.post(url(ended_event), valid_post(ended_event))
    start.assert_called_once()
    # Now that it was queued and marked active, a second request is refused.
    start.reset_mock()
    with django_capture_on_commit_callbacks(execute=True):
        client.post(url(ended_event), valid_post(ended_event))
    start.assert_not_called()


def test_api_order_create_holds_event_lock_until_commit(client, owner, ended_event, mocker):
    from eventyay.base.models import Product, Quota

    with scope(event=ended_event, organizer=ended_event.organizer):
        product = Product.objects.create(event=ended_event, name='Ticket', default_price=10)
        quota = Quota.objects.create(event=ended_event, name='Default', size=10)
        quota.products.add(product)

    lock_events = []
    original_lock = type(ended_event).lock

    def tracked_lock(self, *args, **kwargs):
        ctx = original_lock(self, *args, **kwargs)
        lock_events.append('acquire')
        return ctx

    mocker.patch.object(type(ended_event), 'lock', tracked_lock)
    client.force_login(owner)
    response = client.post(
        f'/api/v1/organizers/{ended_event.organizer.slug}/events/{ended_event.slug}/orders/',
        data={
            'email': 'api-buyer@example.org',
            'positions': [{'product': product.pk, 'price': '10.00'}],
        },
        content_type='application/json',
    )
    assert response.status_code == 201
    # Lock acquired once by OrderViewSet.create, not nested inside OrderCreateSerializer.create.
    assert lock_events == ['acquire']


def test_stalled_run_recovery_coordinates_with_manual_resume(
    client, owner, ended_event, mocker, django_capture_on_commit_callbacks
):
    from django.core.cache import cache

    from eventyay.base.services.event_anonymization import (
        ANONYMIZATION_RUN_QUEUE_TIMEOUT,
        clear_anonymization_run_active,
        recover_stalled_anonymization_runs,
    )

    cache.clear()
    reconciler_start = mocker.patch('eventyay.base.services.event_anonymization.anonymize_event.apply_async')
    with scope(event=ended_event, organizer=ended_event.organizer):
        run = EventAnonymizationRun.objects.create(event=ended_event, trigger='manual', status='running')
        EventAnonymizationRun.objects.filter(pk=run.pk).update(started=now() - timedelta(minutes=5))
    clear_anonymization_run_active(run.pk)

    mark_active = mocker.spy(cache, 'set')
    open_session(client, owner)
    # Reconciler claims the run (even before on_commit queues it); manual resume must not also queue it.
    with django_capture_on_commit_callbacks(execute=True):
        recover_stalled_anonymization_runs(sender=None)
        client.post(url(ended_event), valid_post(ended_event))

    reconciler_start.assert_called_once()
    assert any(
        call.kwargs.get('timeout') == ANONYMIZATION_RUN_QUEUE_TIMEOUT for call in mark_active.call_args_list
    )


def test_queued_and_active_runs_survive_past_five_minute_marker_window(
    client, owner, ended_event, mocker, monkeypatch, django_capture_on_commit_callbacks
):
    import time

    from django.core.cache import cache

    from eventyay.base.services import event_anonymization
    from eventyay.base.services.event_anonymization import (
        ANONYMIZATION_RUN_ACTIVE_TIMEOUT,
        ANONYMIZATION_RUN_QUEUE_TIMEOUT,
        anonymize_event,
        is_anonymization_run_stalled,
    )

    cache.clear()
    queue_start = mocker.patch('eventyay.control.views.event.anonymize_event.apply_async')
    set_spy = mocker.spy(cache, 'set')
    open_session(client, owner)
    with django_capture_on_commit_callbacks(execute=True):
        client.post(url(ended_event), valid_post(ended_event))
    queue_start.assert_called_once()

    with scope(event=ended_event, organizer=ended_event.organizer):
        run = EventAnonymizationRun.objects.get(event=ended_event)
    assert any(
        call.args[0] == f'eventyay:anonymization_run_active:{run.pk}'
        and call.kwargs.get('timeout') == ANONYMIZATION_RUN_QUEUE_TIMEOUT
        for call in set_spy.call_args_list
    )
    assert ANONYMIZATION_RUN_QUEUE_TIMEOUT > ANONYMIZATION_RUN_ACTIVE_TIMEOUT
    assert not is_anonymization_run_stalled(run)

    # While anonymize_event is actively running, the heartbeat keeps refreshing the active marker.
    monkeypatch.setattr(event_anonymization, 'ANONYMIZATION_RUN_HEARTBEAT_INTERVAL', 0.01)
    set_spy.reset_mock()

    def slow_records(event):
        time.sleep(0.05)
        return {}

    monkeypatch.setattr(event_anonymization, 'anonymize_event_records', slow_records)
    anonymize_event.apply(args=(ended_event.pk, 'manual', owner.pk), throw=True).get()
    assert any(
        call.args[0] == f'eventyay:anonymization_run_active:{run.pk}'
        and call.kwargs.get('timeout') == ANONYMIZATION_RUN_ACTIVE_TIMEOUT
        for call in set_spy.call_args_list
    )
    assert cache.get(f'eventyay:anonymization_run_active:{run.pk}') is None


def test_danger_zone_shows_completed_anonymization_status(client, owner, ended_event):
    with scope(event=ended_event, organizer=ended_event.organizer):
        EventAnonymizationRun.objects.create(
            event=ended_event, trigger='manual', status='completed', finished=now()
        )
    client.force_login(owner)
    settings_url = f'/common/event/{ended_event.organizer.slug}/{ended_event.slug}/settings/'
    html = client.get(settings_url).content.decode()
    assert 'ticketing data was anonymized on' in html
    assert 'View status' in html
