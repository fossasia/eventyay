from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event as ThreadingEvent

import pytest
from django.apps import apps
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.db import OperationalError, connection, connections, transaction
from django.http import Http404
from django.test import RequestFactory
from django.utils.timezone import now
from django_scopes import scope
from rest_framework.permissions import IsAuthenticated
from rest_framework.test import APIRequestFactory, force_authenticate

from eventyay.api.serializers.waitinglist import WaitingListSerializer
from eventyay.api.views.waitinglist import WaitingListViewSet
from eventyay.base.models import Event, Team, WaitingListEntry
from eventyay.base.models.waitinglist import WaitingListException
from eventyay.base.services.locking import LockReleaseException, LockTimeoutException, release_event
from eventyay.base.services.waitinglist import assign_automatically, process_waitinglist
from eventyay.control.views.waitinglist import EntryDelete


postgresql_transaction = pytest.mark.django_db(
    transaction=True, available_apps=[app.name for app in apps.get_app_configs()]
)
requires_postgresql = pytest.mark.skipif(connection.vendor != 'postgresql', reason='Requires PostgreSQL row locks.')


@pytest.fixture
def ticket(event, settings):
    settings.HAS_REDIS = False
    with scope(organizer=event.organizer, event=event):
        yield event.products.create(name='Ticket', default_price=23)


@pytest.fixture
def waiting_entry(ticket, event):
    return event.waitinglistentries.create(product=ticket, email='guest@example.test')


@pytest.fixture
def voucher_mail(mocker):
    return mocker.patch('eventyay.base.models.waitinglist.mail')


@pytest.fixture
def api_user(mocker, request):
    """Isolate the user cache write in these committed database tests."""
    mocker.patch('eventyay.base.models.cache.VersionedModel._set_cache_version_sync')
    return request.getfixturevalue('user')


@pytest.mark.parametrize('assigned', [False, True], ids=['empty', 'assigned-only'])
def test_process_waitinglist_skips_idle_events(event, ticket, assigned, mocker, django_assert_num_queries):
    event.settings.set('waiting_list_auto', True)
    if assigned:
        event.waitinglistentries.create(
            product=ticket, email='guest@example.test', voucher=event.vouchers.create(product=ticket)
        )
    enqueue = mocker.patch.object(assign_automatically, 'apply_async')

    with django_assert_num_queries(1):
        process_waitinglist(sender=None)

    enqueue.assert_not_called()


@pytest.mark.parametrize('signups_enabled', [True, False])
def test_process_waitinglist_queues_only_the_event_with_pending_entries(event, waiting_entry, signups_enabled, mocker):
    event.settings.set('waiting_list_auto', True)
    event.settings.set('waiting_list_enabled', signups_enabled)
    idle = Event.objects.create(
        organizer=event.organizer, name='Idle', slug='idle', date_from=event.date_from, live=True
    )
    with scope(event=idle):
        idle.settings.set('waiting_list_auto', True)
    enqueue = mocker.patch.object(assign_automatically, 'apply_async')

    process_waitinglist(sender=None)

    enqueue.assert_called_once_with(args=(event.pk,))


def test_process_waitinglist_queues_once_across_subevents(event, ticket, mocker):
    event.settings.set('waiting_list_auto', True)
    event.has_subevents = True
    event.presale_end = now() - timedelta(days=1)
    event.save(update_fields=['has_subevents', 'presale_end'])
    for index in range(2):
        date = event.subevents.create(name=f'Date {index}', date_from=event.date_from + timedelta(days=index))
        event.waitinglistentries.create(product=ticket, subevent=date, email=f'guest{index}@example.test')
    enqueue = mocker.patch.object(assign_automatically, 'apply_async')

    process_waitinglist(sender=None)

    enqueue.assert_called_once_with(args=(event.pk,))


@pytest.mark.parametrize('reason', ['not_live', 'auto_disabled', 'presale_ended'])
def test_process_waitinglist_skips_ineligible_events(event, waiting_entry, reason, mocker):
    event.settings.set('waiting_list_auto', reason != 'auto_disabled')
    event.live = reason != 'not_live'
    if reason == 'presale_ended':
        event.presale_end = now() - timedelta(days=1)
    event.save(update_fields=['live', 'presale_end'])
    enqueue = mocker.patch.object(assign_automatically, 'apply_async')

    process_waitinglist(sender=None)

    enqueue.assert_not_called()


def test_send_after_quota_becomes_unlimited(event, ticket, waiting_entry, voucher_mail):
    quota = event.quotas.create(name='Ticket quota', size=0)
    quota.products.add(ticket)
    with pytest.raises(WaitingListException, match='currently not available'):
        waiting_entry.send_voucher()
    voucher_mail.assert_not_called()

    quota.size = None
    quota.save(update_fields=['size'])
    waiting_entry.send_voucher()

    assert waiting_entry.voucher.block_quota
    assert waiting_entry.voucher.product_id == ticket.pk
    voucher_mail.assert_called_once()
    assert voucher_mail.call_args.args[0] == waiting_entry.email


def test_send_notifies_once_when_lock_release_fails(event, waiting_entry, voucher_mail, mocker):
    stale_entry = event.waitinglistentries.get(pk=waiting_entry.pk)

    def release_then_fail(locked_event):
        release_event(locked_event)
        raise LockReleaseException()

    release = mocker.patch('eventyay.base.services.locking.release_event', side_effect=release_then_fail)
    waiting_entry.send_voucher()
    release.assert_called_once()
    release.side_effect = release_event
    with pytest.raises(WaitingListException, match='already been sent'):
        stale_entry.send_voucher()

    assert event.vouchers.count() == 1
    voucher_mail.assert_called_once()
    assert voucher_mail.call_args.args[0] == waiting_entry.email


def test_send_auto_retries_only_remaining_entries_on_requested_date(event, ticket, voucher_mail, mocker):
    waitinglist_log = mocker.patch('eventyay.base.models.waitinglist.log_event')
    event.has_subevents = True
    event.save(update_fields=['has_subevents'])
    date = event.subevents.create(name='First date', date_from=event.date_from, active=True)
    other_date = event.subevents.create(name='Other date', date_from=event.date_from, active=True)
    for number, subevent in enumerate((date, date, other_date)):
        event.waitinglistentries.create(product=ticket, subevent=subevent, email=f'guest{number}@example.test')

    real_lock = Event.lock
    attempts = 0

    def fail_second_booking_lock(locked_event):
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            raise LockTimeoutException()
        return real_lock(locked_event)

    mocker.patch.object(Event, 'lock', fail_second_booking_lock)
    result = assign_automatically.apply(kwargs={'event_id': event.pk, 'subevent_id': str(date.pk)})

    assert result.get() == 2
    assert attempts == 3
    assert [call.args[0] for call in voucher_mail.call_args_list] == ['guest0@example.test', 'guest1@example.test']
    assert event.waitinglistentries.get(subevent=other_date).voucher_id is None
    waitinglist_log.assert_not_called()


@pytest.mark.parametrize(
    'unavailable',
    ['event_ended', 'date_ended', 'date_inactive', 'product_inactive', 'variation_expired', 'variation_inactive'],
)
def test_assign_automatically_rechecks_availability(event, ticket, voucher_mail, unavailable):
    presale_end = now() - timedelta(days=1)
    subevent = None
    variation = None
    if unavailable == 'event_ended':
        event.presale_end = presale_end
        event.save(update_fields=['presale_end'])
    elif unavailable in ('date_ended', 'date_inactive'):
        event.has_subevents = True
        event.save(update_fields=['has_subevents'])
        subevent = event.subevents.create(
            name='Workshop date',
            date_from=event.date_from,
            active=unavailable != 'date_inactive',
            presale_end=presale_end if unavailable == 'date_ended' else None,
        )
    elif unavailable in ('variation_expired', 'variation_inactive'):
        variation = ticket.variations.create(
            value='Early bird',
            active=unavailable != 'variation_inactive',
            available_until=presale_end if unavailable == 'variation_expired' else None,
        )
    else:
        ticket.active = False
        ticket.save(update_fields=['active'])

    quota = event.quotas.create(name='Available quota', size=None if variation else 1, subevent=subevent)
    if variation:
        quota.variations.add(variation)
    else:
        quota.products.add(ticket)
    entry = event.waitinglistentries.create(
        product=ticket, variation=variation, subevent=subevent, email='guest@example.test'
    )

    result = assign_automatically.apply(kwargs={'event_id': event.pk})

    assert result.get() == 0
    entry.refresh_from_db()
    assert entry.voucher_id is None
    assert not event.vouchers.exists()
    voucher_mail.assert_not_called()

    if unavailable == 'variation_expired':
        # Manual override remains allowed even when a variation's sales window has ended.
        entry.send_voucher()
        entry.refresh_from_db()
        assert entry.voucher_id is not None
        assert entry.voucher.variation_id == variation.pk
        voucher_mail.assert_called_once()


def test_assign_automatically_reserves_available_variation_with_unlimited_quota(event, ticket, voucher_mail):
    variation = ticket.variations.create(value='Unlimited', available_until=now() + timedelta(days=1))
    event.quotas.create(name='Unlimited variation quota', size=None).variations.add(variation)
    entry = event.waitinglistentries.create(product=ticket, variation=variation, email='guest@example.test')

    result = assign_automatically.apply(kwargs={'event_id': event.pk})

    assert result.get() == 1
    entry.refresh_from_db()
    assert entry.voucher_id is not None
    assert entry.voucher.variation_id == variation.pk
    voucher_mail.assert_called_once()


def test_assign_automatically_reserves_variation_for_highest_priority(event, ticket, voucher_mail):
    variation = ticket.variations.create(value='Large')
    event.quotas.create(name='Variation quota', size=1).variations.add(variation)
    first = event.waitinglistentries.create(product=ticket, variation=variation, email='first@example.test')
    priority = event.waitinglistentries.create(
        product=ticket, variation=variation, email='priority@example.test', priority=1
    )

    result = assign_automatically.apply(kwargs={'event_id': event.pk})

    assert result.get() == 1
    priority.refresh_from_db()
    first.refresh_from_db()
    assert priority.voucher.product_id == ticket.pk
    assert priority.voucher.variation_id == variation.pk
    assert priority.voucher.block_quota
    assert first.voucher_id is None
    voucher_mail.assert_called_once()
    assert voucher_mail.call_args.args[0] == priority.email


def test_assign_automatically_skips_entry_moved_to_another_date(event, ticket, voucher_mail, mocker):
    event.has_subevents = True
    event.save(update_fields=['has_subevents'])
    date = event.subevents.create(name='Requested date', date_from=event.date_from, active=True)
    other_date = event.subevents.create(name='Other date', date_from=event.date_from, active=True)
    moved = event.waitinglistentries.create(product=ticket, subevent=date, email='moved@example.test', priority=1)
    stays = event.waitinglistentries.create(product=ticket, subevent=date, email='stays@example.test')
    send_voucher = WaitingListEntry.send_voucher

    def move_before_reservation(entry, **kwargs):
        if entry.pk == moved.pk:
            event.waitinglistentries.filter(pk=moved.pk).update(subevent=other_date)
        return send_voucher(entry, **kwargs)

    mocker.patch.object(WaitingListEntry, 'send_voucher', move_before_reservation)
    result = assign_automatically.apply(kwargs={'event_id': event.pk, 'subevent_id': date.pk})

    assert result.get() == 1
    moved.refresh_from_db()
    stays.refresh_from_db()
    assert moved.voucher_id is None
    assert stays.voucher.subevent_id == date.pk
    voucher_mail.assert_called_once()
    assert voucher_mail.call_args.args[0] == stays.email


def dispatch_waiting_list_request(event, entry, user, method, action, data=None):
    request = getattr(APIRequestFactory(), method)('/', data or {}, format='json')
    request.event = event
    request.organizer = event.organizer
    force_authenticate(request, user=user)
    view = WaitingListViewSet.as_view({method: action}, permission_classes=[IsAuthenticated])
    with scope(organizer=event.organizer, event=event):
        return view(request, pk=entry.pk)


@postgresql_transaction
@requires_postgresql
@pytest.mark.parametrize('locked_resource', ['entry', 'product', 'variation', 'quota'])
def test_send_voucher_returns_conflict_while_row_is_locked(
    event, ticket, waiting_entry, api_user, voucher_mail, locked_resource
):
    quota = event.quotas.create(name='Ticket quota', size=None)
    if locked_resource == 'variation':
        locked_row = ticket.variations.create(value='Large')
        waiting_entry.variation = locked_row
        waiting_entry.save(update_fields=['variation'])
        quota.variations.add(locked_row)
    else:
        quota.products.add(ticket)
        locked_row = {'entry': waiting_entry, 'product': ticket, 'quota': quota}[locked_resource]

    def send_in_other_connection():
        try:
            return dispatch_waiting_list_request(event, waiting_entry, api_user, 'post', 'send_voucher')
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            type(locked_row).objects.select_for_update().get(pk=locked_row.pk)
            response = executor.submit(send_in_other_connection).result(timeout=15)
            assert response.status_code == 409
            assert response['Retry-After'] == '5'
            waiting_entry.refresh_from_db()
            assert waiting_entry.voucher_id is None
            voucher_mail.assert_not_called()

    response = dispatch_waiting_list_request(event, waiting_entry, api_user, 'post', 'send_voucher')
    assert response.status_code == 204
    voucher_mail.assert_called_once()


@postgresql_transaction
@requires_postgresql
def test_patch_waits_for_reservation_before_validation(event, waiting_entry, api_user, voucher_mail, mocker):
    validate = mocker.spy(WaitingListSerializer, 'validate')
    update = {'email': 'different@example.test'}

    def patch_in_other_connection():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '500ms'")
            return dispatch_waiting_list_request(event, waiting_entry, api_user, 'patch', 'partial_update', update)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            waiting_entry.send_voucher()
            conflict_response = executor.submit(patch_in_other_connection).result(timeout=15)
            assert conflict_response.status_code == 409
            assert conflict_response['Retry-After'] == '5'
            validate.assert_not_called()

    response = dispatch_waiting_list_request(event, waiting_entry, api_user, 'patch', 'partial_update', update)
    assert response.status_code == 403
    waiting_entry.refresh_from_db()
    assert waiting_entry.email == 'guest@example.test'
    assert waiting_entry.voucher_id


@postgresql_transaction
@requires_postgresql
def test_delete_waits_for_reservation_before_deletion(event, waiting_entry, api_user, voucher_mail):
    def delete_in_other_connection():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '500ms'")
            return dispatch_waiting_list_request(event, waiting_entry, api_user, 'delete', 'destroy')
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            waiting_entry.send_voucher()
            conflict_response = executor.submit(delete_in_other_connection).result(timeout=15)
            assert conflict_response.status_code == 409
            assert conflict_response['Retry-After'] == '5'

    response = dispatch_waiting_list_request(event, waiting_entry, api_user, 'delete', 'destroy')
    assert response.status_code == 403
    assert WaitingListEntry.objects.filter(pk=waiting_entry.pk).exists()
    waiting_entry.refresh_from_db()
    assert waiting_entry.voucher_id is not None


@pytest.mark.parametrize(
    ('method', 'action', 'payload'),
    [
        ('patch', 'partial_update', {'email': 'new@example.test'}),
        ('delete', 'destroy', None),
    ],
)
def test_api_update_and_delete_propagate_unrelated_operational_errors(
    event, waiting_entry, api_user, mocker, method, action, payload
):
    mocker.patch.object(WaitingListViewSet, 'get_object', side_effect=OperationalError('connection lost'))
    with pytest.raises(OperationalError, match='connection lost'):
        dispatch_waiting_list_request(event, waiting_entry, api_user, method, action, payload)


@postgresql_transaction
@requires_postgresql
def test_organizer_delete_waits_for_reservation_before_deletion(event, waiting_entry, api_user, voucher_mail, mocker):
    with scope(organizer=event.organizer):
        team = Team.objects.create(
            organizer=event.organizer, name='Waitinglist Team', all_events=True, can_change_orders=True
        )
        team.members.add(api_user)

    entered_form_valid = ThreadingEvent()
    original_form_valid = EntryDelete.form_valid

    def signal_and_delete(view, form):
        entered_form_valid.set()
        return original_form_valid(view, form)

    mocker.patch.object(EntryDelete, 'form_valid', signal_and_delete)

    def organizer_delete_in_other_connection():
        try:
            request = RequestFactory().post('/')
            request.event = event
            request.organizer = event.organizer
            request.user = api_user
            request.session = SessionStore()
            request._messages = FallbackStorage(request)
            view = EntryDelete.as_view()
            with scope(organizer=event.organizer, event=event):
                return view(request, entry=waiting_entry.pk)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            waiting_entry.send_voucher()
            future = executor.submit(organizer_delete_in_other_connection)
            assert entered_form_valid.wait(timeout=5)
            # Confirm organizer deletion is blocked waiting on the locked entry row.
            assert not future.done()

        with pytest.raises(Http404):
            future.result(timeout=15)

    assert WaitingListEntry.objects.filter(pk=waiting_entry.pk).exists()
    waiting_entry.refresh_from_db()
    assert waiting_entry.voucher_id is not None


def test_assign_automatically_rechecks_when_capacity_becomes_available_between_entries(
    event, ticket, voucher_mail, mocker
):
    quota = event.quotas.create(name='Dynamic quota', size=0)
    quota.products.add(ticket)
    first = event.waitinglistentries.create(product=ticket, email='first@example.test', priority=1)
    second = event.waitinglistentries.create(product=ticket, email='second@example.test')

    original_send = WaitingListEntry.send_voucher

    def free_capacity_after_first_attempt(entry, **kwargs):
        try:
            return original_send(entry, **kwargs)
        finally:
            if entry.pk == first.pk:
                quota.size = 1
                quota.save(update_fields=['size'])

    mocker.patch.object(WaitingListEntry, 'send_voucher', free_capacity_after_first_attempt)
    result = assign_automatically.apply(kwargs={'event_id': event.pk})

    assert result.get() == 1
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.voucher_id is None
    assert second.voucher_id is not None
    voucher_mail.assert_called_once()
    assert voucher_mail.call_args.args[0] == second.email


def test_assign_automatically_skips_unavailable_product_after_first_check(event, ticket, voucher_mail, mocker):
    waitinglist_log = mocker.patch('eventyay.base.models.waitinglist.log_event')
    sold_out = event.products.create(name='Sold out ticket', default_price=10)
    sold_out_quota = event.quotas.create(name='Sold out quota', size=0)
    sold_out_quota.products.add(sold_out)
    for idx in range(3):
        event.waitinglistentries.create(product=sold_out, email=f'soldout{idx}@example.test')

    # An anonymized entry on the available ticket must not mark the ticket unavailable.
    event.waitinglistentries.create(product=ticket, email='invalid-email')
    eligible_entry = event.waitinglistentries.create(product=ticket, email='available@example.test')

    lock_spy = mocker.spy(Event, 'lock')
    result = assign_automatically.apply(kwargs={'event_id': event.pk})

    assert result.get() == 1
    # Locked once for sold_out (then skipped for its remaining 2 entries) + twice for ticket entries.
    assert lock_spy.call_count == 3
    eligible_entry.refresh_from_db()
    assert eligible_entry.voucher_id is not None
    assert [call.args[0] for call in voucher_mail.call_args_list] == ['available@example.test']
    waitinglist_log.assert_called_once()


def test_assign_automatically_rechecks_locked_product_state_and_preserves_manual_override(
    event, ticket, voucher_mail, monkeypatch
):
    variation = ticket.variations.create(value='Standard', active=True)
    quota = event.quotas.create(name='Variation quota', size=0)
    quota.variations.add(variation)
    entry = event.waitinglistentries.create(product=ticket, variation=variation, email='guest@example.test')

    original_refresh = WaitingListEntry.refresh_from_db

    def deactivate_product_and_open_quota(self, *args, **kwargs):
        original_refresh(self, *args, **kwargs)
        if self.pk == entry.pk:
            # Simulate a concurrent product deactivation and quota expansion after entry refresh.
            type(ticket).objects.filter(pk=ticket.pk).update(active=False)
            type(quota).objects.filter(pk=quota.pk).update(size=None)

    with monkeypatch.context() as mp:
        mp.setattr(WaitingListEntry, 'refresh_from_db', deactivate_product_and_open_quota)
        result = assign_automatically.apply(kwargs={'event_id': event.pk})

    assert result.get() == 0
    entry.refresh_from_db()
    assert entry.voucher_id is None
    voucher_mail.assert_not_called()

    # Manual assignment (eligible=None) still overrides product active state when quota allows it.
    ticket.active = False
    ticket.save(update_fields=['active'])
    quota.size = None
    quota.save(update_fields=['size'])
    entry.send_voucher()
    entry.refresh_from_db()
    assert entry.voucher_id is not None
    voucher_mail.assert_called_once()


def test_assign_automatically_rechecks_event_dates_changed_after_entry_refresh(
    event, ticket, waiting_entry, voucher_mail, monkeypatch
):
    event.quotas.create(name='Ticket quota', size=1).products.add(ticket)
    original_refresh = WaitingListEntry.refresh_from_db

    def end_presale_after_refresh(self, *args, **kwargs):
        original_refresh(self, *args, **kwargs)
        if self.pk == waiting_entry.pk:
            # Simulate an organizer closing sales after the entry and its event were read.
            Event.objects.filter(pk=event.pk).update(presale_end=now() - timedelta(days=1))

    with monkeypatch.context() as mp:
        mp.setattr(WaitingListEntry, 'refresh_from_db', end_presale_after_refresh)
        result = assign_automatically.apply(kwargs={'event_id': event.pk})

    assert result.get() == 0
    waiting_entry.refresh_from_db()
    assert waiting_entry.voucher_id is None
    assert not event.vouchers.exists()
    voucher_mail.assert_not_called()
