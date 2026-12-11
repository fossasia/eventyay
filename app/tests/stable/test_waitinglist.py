from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from django.apps import apps
from django.db import OperationalError, connection, connections, transaction
from django.utils.timezone import now
from django_scopes import scope
from psycopg import errors as pg_errors
from rest_framework.permissions import IsAuthenticated
from rest_framework.test import APIRequestFactory, force_authenticate

from eventyay.api.serializers.waitinglist import WaitingListSerializer
from eventyay.api.views.waitinglist import WaitingListViewSet
from eventyay.base.models import Event, WaitingListEntry
from eventyay.base.models.waitinglist import WaitingListException
from eventyay.base.services.locking import LockReleaseException, LockTimeoutException, release_event
from eventyay.base.services.waitinglist import assign_automatically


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


@pytest.mark.parametrize('unavailable', ['event_ended', 'date_ended', 'date_inactive', 'product_inactive'])
def test_assign_automatically_rechecks_availability(event, ticket, voucher_mail, unavailable):
    presale_end = now() - timedelta(days=1)
    subevent = None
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
    else:
        ticket.active = False
        ticket.save(update_fields=['active'])

    event.quotas.create(name='Available quota', size=1, subevent=subevent).products.add(ticket)
    entry = event.waitinglistentries.create(product=ticket, subevent=subevent, email='guest@example.test')

    result = assign_automatically.apply(kwargs={'event_id': event.pk})

    assert result.get() == 0
    entry.refresh_from_db()
    assert entry.voucher_id is None
    assert not event.vouchers.exists()
    voucher_mail.assert_not_called()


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
            with pytest.raises(OperationalError) as error:
                executor.submit(patch_in_other_connection).result(timeout=15)
            assert isinstance(error.value.__cause__, pg_errors.LockNotAvailable)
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
            with pytest.raises(OperationalError) as error:
                executor.submit(delete_in_other_connection).result(timeout=15)
            assert isinstance(error.value.__cause__, pg_errors.LockNotAvailable)

    response = dispatch_waiting_list_request(event, waiting_entry, api_user, 'delete', 'destroy')
    assert response.status_code == 403
    assert WaitingListEntry.objects.filter(pk=waiting_entry.pk).exists()
    waiting_entry.refresh_from_db()
    assert waiting_entry.voucher_id is not None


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
