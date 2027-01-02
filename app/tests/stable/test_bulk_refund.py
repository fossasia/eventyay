from decimal import Decimal
from unittest.mock import patch

import pytest
from celery.exceptions import BackendError, Retry
from django.core import mail
from django.db import DatabaseError, connection
from django.utils.translation import get_language, override
from django_scopes import scope
from i18nfield.strings import LazyI18nString
from kombu.exceptions import OperationalError as KombuOperationalError
from redis.exceptions import ConnectionError as RedisConnectionError

from eventyay.base.email import SendGridEmail
from eventyay.base.models import (
    Event,
    GiftCard,
    LogEntry,
    Order,
    OrderPayment,
    OrderRefund,
    OrderRefundBatch,
    OrderRefundBatchItem,
    TeamAPIToken,
)
from eventyay.base.payment import GiftCardPayment, PaymentException
from eventyay.base.services import bulk_refunds
from eventyay.base.services.bulk_refunds import (
    bulk_refund_selection_snapshot,
    compute_order_refund_amount,
    create_bulk_refund_batch,
    process_bulk_refund_batch,
    process_bulk_refund_item,
    reconcile_bulk_refund_items,
)
from eventyay.base.services.mail import mail_send_task
from eventyay.base.services.orders import OrderError
from eventyay.control.logdisplay import eventyaycontrol_logentry_display
from tests.testutils.bulk_refunds import (
    create_paid_order,
    create_split_paid_order,
    create_unpaid_order,
    enable_refund_methods,
)


pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def site_url(settings):
    settings.SITE_URL = 'https://testserver'


def run_batch(event, user, codes, key, **options):
    options.setdefault('mode', OrderRefundBatch.MODE_FULL)
    batch, _created = create_bulk_refund_batch(
        event=event, order_codes=codes, idempotency_key=key, user=user, **options
    )
    batch.refresh_from_db()
    return batch


def items_by_code(event, batch):
    with scope(event=event, organizer=event.organizer):
        return {item.order.code: item for item in batch.items.select_related('order')}


def test_percentage_refund_logs_note_and_notifies_attendees(event, user):
    enable_refund_methods(event, 'manual')
    first = create_paid_order(event, code='PCT001', amount='100.00', email='a@example.com')
    second = create_paid_order(event, code='PCT002', amount='40.00', email='b@example.com')

    mail.outbox.clear()
    batch = run_batch(
        event,
        user,
        [first.code, second.code],
        'pct-50',
        mode=OrderRefundBatch.MODE_PERCENTAGE,
        percentage=Decimal('50'),
        refund_method=OrderRefundBatch.METHOD_MANUAL,
        manual_state='done',
        internal_note='Approved by finance',
        notify_attendee=True,
    )

    assert batch.status == OrderRefundBatch.STATUS_COMPLETED
    assert batch.processed_orders == 2
    items = items_by_code(event, batch)
    assert items['PCT001'].status == OrderRefundBatchItem.STATUS_SUCCEEDED
    assert items['PCT001'].refunded_amount == Decimal('50.00')
    assert items['PCT002'].refunded_amount == Decimal('20.00')
    with scope(event=event, organizer=event.organizer):
        assert first.payment_refund_sum == Decimal('50.00')
        assert second.payment_refund_sum == Decimal('20.00')
        for order in (first, second):
            assert order.all_logentries().filter(action_type='eventyay.event.order.refund.note').exists()
    assert len(mail.outbox) == 2
    for message, order in zip(mail.outbox, (first, second), strict=True):
        assert order.code in message.subject
        assert f'Refund status for order {order.code}:' in message.body


def test_pending_refund_commit_cache_failure_does_not_skip_followup(event, user, django_capture_on_commit_callbacks):
    order = create_paid_order(event, code='CACHEFAIL', amount='100.00', email='a@example.com')
    with scope(event=event, organizer=event.organizer):
        batch = OrderRefundBatch.objects.create(
            event=event,
            idempotency_key='cache-failure',
            order_action=OrderRefundBatch.ACTION_MARK_PENDING,
            internal_note='Refund approved',
            notify_attendee=True,
        )
        refund = order.refunds.create(
            payment=order.payments.get(),
            provider='manual',
            amount=Decimal('50'),
            state=OrderRefund.REFUND_STATE_DONE,
            source=OrderRefund.REFUND_SOURCE_ADMIN,
        )
        item = batch.items.create(
            order=order,
            status=OrderRefundBatchItem.STATUS_PROCESSING,
            requested_amount=Decimal('50'),
            refund_ids=[refund.pk],
        )
        with (
            patch(
                'eventyay.base.services.orders.order_modified.send', side_effect=RedisConnectionError('cache down')
            ) as signal,
            patch.object(bulk_refunds, 'send_attendee_refund_notification') as notify,
            django_capture_on_commit_callbacks(execute=True) as callbacks,
        ):
            bulk_refunds.finalize_item(event, batch, item, user)
        assert callbacks
        signal.assert_called_once()
        notify.assert_called_once()
        order.refresh_from_db()
        item.refresh_from_db()
        assert order.status == Order.STATUS_PENDING
        assert item.status == OrderRefundBatchItem.STATUS_SUCCEEDED
        assert order.all_logentries().filter(action_type='eventyay.event.order.refund.note').exists()


@pytest.mark.parametrize('has_creator, expected', [(True, 'de'), (False, 'fr')])
def test_batch_messages_use_creator_or_event_language(event, user, has_creator, expected):
    user.locale = 'de'
    user.save(update_fields=['locale'])
    event.locale = 'fr'
    event.save(update_fields=['locale'])
    order = create_unpaid_order(event, code='LOCALE')

    def localized_message(message):
        return f'{get_language().split("-", 1)[0]}: {message}'

    with override('en'), patch.object(bulk_refunds, '_', side_effect=localized_message):
        batch = run_batch(
            event, user if has_creator else None, [order.code], 'worker-language',
            refund_method=OrderRefundBatch.METHOD_MANUAL,
        )
        assert get_language() == 'en'

    assert items_by_code(event, batch)[order.code].message == f'{expected}: No refundable balance remaining.'


def test_fixed_amount_is_capped_to_balance_and_pending_amounts_are_reported_separately(event, user):
    enable_refund_methods(event, 'manual')
    large = create_paid_order(event, code='FIX001', amount='100.00')
    small = create_paid_order(event, code='FIX002', amount='20.00')

    batch = run_batch(
        event,
        user,
        [large.code, small.code],
        'fixed-30',
        mode=OrderRefundBatch.MODE_PARTIAL,
        partial_amount=Decimal('30.00'),
        refund_method=OrderRefundBatch.METHOD_MANUAL,
        manual_state='created',
        order_action=OrderRefundBatch.ACTION_MARK_REFUNDED,
    )

    items = items_by_code(event, batch)
    assert items['FIX001'].requested_amount == Decimal('30.00')
    assert items['FIX002'].requested_amount == Decimal('20.00')
    for item in items.values():
        # Manual refunds kept as to-do are pending: reserved on the balance, not counted as refunded.
        assert item.status == OrderRefundBatchItem.STATUS_PENDING
        assert item.refunded_amount == Decimal('0.00')
    with scope(event=event, organizer=event.organizer):
        large.refresh_from_db()
        small.refresh_from_db()
        assert large.payment_refund_sum == Decimal('70.00')
        assert small.payment_refund_sum == Decimal('0.00')
        assert large.status == Order.STATUS_CANCELED
        assert small.status == Order.STATUS_CANCELED
        reconciled = list(batch.items.order_by('pk'))
        reconcile_bulk_refund_items(reconciled)
    assert [item.pending_amount for item in reconciled] == [Decimal('30.00'), Decimal('20.00')]


def test_auto_refund_falls_back_to_manual_and_issues_new_gift_cards(event, user):
    enable_refund_methods(event, 'manual', 'giftcard', original=True)
    card = event.organizer.issued_gift_cards.create(secret='BULKGC01', currency='USD')
    card_order = create_paid_order(
        event,
        code='GCORD1',
        amount='30.00',
        provider='giftcard',
        email='existing-gc@example.com',
        payment_info={'gift_card': card.pk},
    )
    manual_order = create_paid_order(event, code='MANOR1', amount='25.00')

    mail.outbox.clear()
    batch = run_batch(
        event,
        user,
        [card_order.code, manual_order.code],
        'auto-fallback',
        refund_method=OrderRefundBatch.METHOD_AUTO,
        manual_fallback=True,
        notify_attendee=True,
    )
    items = items_by_code(event, batch)
    assert items['GCORD1'].status == OrderRefundBatchItem.STATUS_SUCCEEDED
    assert items['GCORD1'].refunded_amount == Decimal('30.00')
    assert items['MANOR1'].status == OrderRefundBatchItem.STATUS_PENDING
    assert card.value == Decimal('30.00')
    # Refunding to an existing card must not mail that card's secret.
    assert len(mail.outbox) == 1
    assert 'BULKGC01' not in mail.outbox[0].body

    new_card_order = create_paid_order(event, code='NEWGC1', amount='15.00', email='new-gc@example.com')
    mail.outbox.clear()
    batch = run_batch(
        event, user, [new_card_order.code], 'new-gift-cards', refund_method=OrderRefundBatch.METHOD_GIFTCARD,
        notify_attendee=True,
    )
    item = items_by_code(event, batch)['NEWGC1']
    assert item.status == OrderRefundBatchItem.STATUS_SUCCEEDED
    with scope(event=event, organizer=event.organizer):
        refund = OrderRefund.objects.get(pk=item.refund_ids[0])
        new_card = GiftCard.objects.get(pk=refund.info_data['gift_card'])
    assert new_card.value == Decimal('15.00')
    # A newly issued card is the refund itself, so its code is sent to the attendee.
    assert new_card.secret in mail.outbox[0].body


def test_provider_failure_does_not_block_other_orders(event, user, caplog):
    enable_refund_methods(event, original=True)
    ok_card = event.organizer.issued_gift_cards.create(secret='OKCARD1', currency='USD')
    failing_card = event.organizer.issued_gift_cards.create(secret='FAILCARD1', currency='USD')
    ok_order = create_paid_order(
        event, code='FAILOK', amount='20.00', provider='giftcard', payment_info={'gift_card': ok_card.pk}
    )
    failing_order = create_paid_order(
        event, code='FAILER', amount='25.00', provider='giftcard', payment_info={'gift_card': failing_card.pk}
    )
    real_execute = GiftCardPayment.execute_refund

    def flaky_execute(self, refund):
        if refund.order.code == 'FAILER':
            raise PaymentException('Provider temporarily unavailable')
        return real_execute(self, refund)

    with patch.object(GiftCardPayment, 'execute_refund', flaky_execute):
        batch = run_batch(
            event,
            user,
            [failing_order.code, ok_order.code],
            'partial-failure',
            refund_method=OrderRefundBatch.METHOD_AUTO,
            order_action=OrderRefundBatch.ACTION_MARK_REFUNDED,
        )

    assert batch.status == OrderRefundBatch.STATUS_COMPLETED
    items = items_by_code(event, batch)
    assert items['FAILER'].status == OrderRefundBatchItem.STATUS_FAILED
    assert 'payment_exception' in items['FAILER'].message
    # The raw provider error reaches neither the organizer nor the logs.
    assert 'Provider temporarily unavailable' not in items['FAILER'].message
    assert 'Provider temporarily unavailable' not in caplog.text
    assert items['FAILOK'].status == OrderRefundBatchItem.STATUS_SUCCEEDED
    with scope(event=event, organizer=event.organizer):
        failing_order.refresh_from_db()
        ok_order.refresh_from_db()
        assert failing_order.status == Order.STATUS_PAID
        assert failing_order.payment_refund_sum == Decimal('25.00')
        assert ok_order.status == Order.STATUS_CANCELED


def test_same_key_returns_existing_batch_and_completed_batch_is_not_rerun(event, user):
    enable_refund_methods(event, 'manual')
    order = create_paid_order(event, code='IDEMP1', amount='50.00')
    options = {
        'mode': OrderRefundBatch.MODE_PARTIAL,
        'partial_amount': Decimal('20.00'),
        'refund_method': OrderRefundBatch.METHOD_MANUAL,
        'manual_state': 'done',
    }
    first, created = create_bulk_refund_batch(
        event=event, order_codes=[order.code], idempotency_key='same-key', user=user, **options
    )
    second, created_again = create_bulk_refund_batch(
        event=event, order_codes=[order.code], idempotency_key='same-key', user=user, **options
    )
    assert created is True
    assert created_again is False
    assert second.pk == first.pk

    process_bulk_refund_batch(event.pk, str(first.pk))
    with scope(event=event, organizer=event.organizer):
        assert order.refunds.count() == 1
        assert order.payment_refund_sum == Decimal('30.00')


def test_refund_history_change_before_execution_skips_the_order(event, user):
    enable_refund_methods(event, 'manual')
    order = create_paid_order(event, code='STALE1', amount='40.00')
    batch, _created = create_bulk_refund_batch(
        event=event,
        order_codes=[order.code],
        idempotency_key='stale-revision',
        mode=OrderRefundBatch.MODE_FULL,
        refund_method=OrderRefundBatch.METHOD_MANUAL,
        user=user,
        enqueue=False,
    )
    with scope(event=event, organizer=event.organizer):
        order.refunds.create(
            provider='manual',
            amount=Decimal('10.00'),
            state=OrderRefund.REFUND_STATE_DONE,
            source=OrderRefund.REFUND_SOURCE_ADMIN,
        )

    process_bulk_refund_batch(event.pk, str(batch.pk))

    item = items_by_code(event, batch)['STALE1']
    assert item.status == OrderRefundBatchItem.STATUS_SKIPPED
    assert 'Refund history changed' in item.message
    with scope(event=event, organizer=event.organizer):
        assert order.refunds.count() == 1


def test_creation_rejects_a_selection_with_missing_orders(event, user):
    enable_refund_methods(event, 'manual')
    order = create_paid_order(event, code='EXIST1', amount='10.00')

    with pytest.raises(OrderError, match='NOPE99'):
        create_bulk_refund_batch(
            event=event,
            order_codes=[order.code, 'NOPE99'],
            idempotency_key='missing-order',
            mode=OrderRefundBatch.MODE_FULL,
            refund_method=OrderRefundBatch.METHOD_MANUAL,
            user=user,
        )
    with scope(event=event, organizer=event.organizer):
        assert not OrderRefundBatch.objects.filter(event=event).exists()


def test_amounts_are_capped_after_currency_rounding(event):
    order = create_paid_order(event, code='JPYCAP', amount='10.60')

    # Rounding 10.60 JPY half-up would give 11, more than the balance.
    assert compute_order_refund_amount(order, OrderRefundBatch.MODE_FULL, 'JPY') == Decimal('10')
    assert compute_order_refund_amount(
        order, OrderRefundBatch.MODE_PERCENTAGE, 'USD', percentage=Decimal('50'), available_amount=Decimal('4.27')
    ) == Decimal('2.14')


def test_execution_never_exceeds_the_recorded_amount(event, user):
    enable_refund_methods(event, 'manual')
    order = create_paid_order(event, code='CAP001', amount='40.00')
    batch, _created = create_bulk_refund_batch(
        event=event,
        order_codes=[order.code],
        idempotency_key='recorded-amount',
        mode=OrderRefundBatch.MODE_FULL,
        refund_method=OrderRefundBatch.METHOD_MANUAL,
        manual_state='done',
        user=user,
        enqueue=False,
    )
    with scope(event=event, organizer=event.organizer):
        order.payments.create(provider='manual', amount=Decimal('25.00'), state=OrderPayment.PAYMENT_STATE_CONFIRMED)

    process_bulk_refund_batch(event.pk, str(batch.pk))

    item = items_by_code(event, batch)['CAP001']
    assert item.status == OrderRefundBatchItem.STATUS_SUCCEEDED
    assert item.refunded_amount == Decimal('40.00')


def test_resubmitting_the_key_retries_a_failed_dispatch(event, user):
    enable_refund_methods(event, 'manual')
    order = create_paid_order(event, code='DISP01', amount='30.00')
    options = {
        'mode': OrderRefundBatch.MODE_FULL,
        'refund_method': OrderRefundBatch.METHOD_MANUAL,
        'manual_state': 'done',
    }
    with patch.object(process_bulk_refund_batch, 'apply_async', side_effect=KombuOperationalError('broker down')):
        batch, created = create_bulk_refund_batch(
            event=event, order_codes=[order.code], idempotency_key='dispatch-retry', user=user, **options
        )
    assert created is True
    assert batch.status == OrderRefundBatch.STATUS_PENDING
    assert batch.dispatched_at is None

    reused, created_again = create_bulk_refund_batch(
        event=event, order_codes=[order.code], idempotency_key='dispatch-retry', user=user, **options
    )
    assert created_again is False
    assert reused.pk == batch.pk
    reused.refresh_from_db()
    assert reused.status == OrderRefundBatch.STATUS_COMPLETED
    assert reused.dispatched_at is not None


def test_worker_survives_a_deleted_item_and_result_backend_errors(event, user):
    enable_refund_methods(event, 'manual')
    deleted = create_paid_order(event, code='DEL001', amount='15.00')
    kept = create_paid_order(event, code='KEEP01', amount='20.00')
    batch, _created = create_bulk_refund_batch(
        event=event,
        order_codes=[deleted.code, kept.code],
        idempotency_key='resilient-worker',
        mode=OrderRefundBatch.MODE_FULL,
        refund_method=OrderRefundBatch.METHOD_MANUAL,
        manual_state='done',
        user=user,
        enqueue=False,
    )
    deleted_item_pk = items_by_code(event, batch)['DEL001'].pk

    def delete_item_then_process(ev, b, item_pk, u):
        if item_pk == deleted_item_pk:
            OrderRefundBatchItem.objects.filter(pk=deleted_item_pk).delete()
        return process_bulk_refund_item(ev, b, item_pk, u)

    with (
        patch.object(process_bulk_refund_batch, 'update_state', side_effect=BackendError('redis down')),
        patch.object(bulk_refunds, 'process_bulk_refund_item', side_effect=delete_item_then_process),
    ):
        process_bulk_refund_batch.apply(args=(event.pk, str(batch.pk)))

    batch.refresh_from_db()
    assert batch.status == OrderRefundBatch.STATUS_COMPLETED
    assert batch.total_orders == 2
    assert batch.processed_orders == 1
    assert items_by_code(event, batch)['KEEP01'].status == OrderRefundBatchItem.STATUS_SUCCEEDED


def test_order_canceled_during_execution_is_not_reopened(event, user):
    enable_refund_methods(event, original=True)
    card = event.organizer.issued_gift_cards.create(secret='CONCCARD1', currency='USD')
    order = create_paid_order(
        event, code='CONC01', amount='25.00', provider='giftcard', payment_info={'gift_card': card.pk}
    )
    real_execute = GiftCardPayment.execute_refund

    def cancel_during_refund(self, refund):
        real_execute(self, refund)
        Order.objects.filter(pk=refund.order_id).update(status=Order.STATUS_CANCELED)

    with patch.object(GiftCardPayment, 'execute_refund', cancel_during_refund):
        batch = run_batch(
            event,
            user,
            [order.code],
            'concurrent-cancel',
            refund_method=OrderRefundBatch.METHOD_AUTO,
            order_action=OrderRefundBatch.ACTION_MARK_PENDING,
        )

    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
    assert order.status == Order.STATUS_CANCELED
    assert items_by_code(event, batch)['CONC01'].status == OrderRefundBatchItem.STATUS_SUCCEEDED


@pytest.mark.parametrize(
    'manual_state,cancel_before_execution',
    [
        # Canceled after creation but before the worker marks it done.
        ('done', True),
        # Canceled after execution while it waits as a to-do, before the order action runs.
        ('created', False),
    ],
)
def test_refund_canceled_meanwhile_fails_the_item_and_skips_the_order_action(
    event, user, manual_state, cancel_before_execution
):
    enable_refund_methods(event, 'manual')
    order = create_paid_order(event, code='RACE01', amount='30.00')
    real_execute = bulk_refunds.execute_refund

    def cancel_concurrently(ev, b, o, refund, u):
        cancel = OrderRefund.objects.filter(pk=refund.pk).update
        if cancel_before_execution:
            cancel(state=OrderRefund.REFUND_STATE_CANCELED)
            return real_execute(ev, b, o, refund, u)
        result = real_execute(ev, b, o, refund, u)
        cancel(state=OrderRefund.REFUND_STATE_CANCELED)
        return result

    with patch.object(bulk_refunds, 'execute_refund', side_effect=cancel_concurrently):
        batch = run_batch(
            event,
            user,
            [order.code],
            'refund-race',
            refund_method=OrderRefundBatch.METHOD_MANUAL,
            manual_state=manual_state,
            order_action=OrderRefundBatch.ACTION_MARK_REFUNDED,
        )

    assert items_by_code(event, batch)['RACE01'].status == OrderRefundBatchItem.STATUS_FAILED
    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
        assert order.refunds.get().state == OrderRefund.REFUND_STATE_CANCELED
    assert order.status == Order.STATUS_PAID


@pytest.mark.parametrize('gift_card_is_local', [True, False])
def test_unexpected_error_fails_the_batch_and_releases_only_unsent_refunds(event, user, gift_card_is_local):
    enable_refund_methods(event, 'manual', 'giftcard', original=True)
    broken = create_split_paid_order(event, code='BRKN01', card_secret='BRKNCARD')
    untouched = create_paid_order(event, code='UNTCH1', amount='15.00')
    batch, _created = create_bulk_refund_batch(
        event=event,
        order_codes=[broken.code, untouched.code],
        idempotency_key='unexpected-error',
        mode=OrderRefundBatch.MODE_FULL,
        refund_method=OrderRefundBatch.METHOD_AUTO,
        manual_fallback=True,
        user=user,
        enqueue=False,
    )
    local_providers = frozenset({'manual', 'giftcard'} if gift_card_is_local else {'manual'})

    with (
        patch.object(bulk_refunds, '_LOCAL_REFUND_PROVIDERS', local_providers),
        patch.object(GiftCardPayment, 'execute_refund', side_effect=RuntimeError('provider SDK crashed')),
        pytest.raises(RuntimeError),
    ):
        process_bulk_refund_batch(event.pk, str(batch.pk))

    batch.refresh_from_db()
    assert batch.status == OrderRefundBatch.STATUS_FAILED
    assert batch.finished is not None
    assert batch.processed_orders == 1
    items = items_by_code(event, batch)
    assert items['BRKN01'].status == OrderRefundBatchItem.STATUS_FAILED
    assert items['UNTCH1'].status == OrderRefundBatchItem.STATUS_QUEUED
    with scope(event=event, organizer=event.organizer):
        refunds = {refund.provider: refund for refund in broken.refunds.all()}
        # The manual refund was never attempted, so it no longer blocks the order balance.
        assert refunds['manual'].state == OrderRefund.REFUND_STATE_CANCELED
        if gift_card_is_local:
            # A failed local gift card refund rolled back, so it is released as well.
            assert refunds['giftcard'].state == OrderRefund.REFUND_STATE_CANCELED
        else:
            # An external provider may have paid out despite the error, so the refund stays reserved.
            assert refunds['giftcard'].state == OrderRefund.REFUND_STATE_CREATED
        assert untouched.refunds.count() == 0


def test_failure_outside_item_processing_still_marks_the_batch_failed(event, user):
    enable_refund_methods(event, 'manual')
    order = create_paid_order(event, code='SYNC01', amount='10.00')
    batch, _created = create_bulk_refund_batch(
        event=event,
        order_codes=[order.code],
        idempotency_key='sync-failure',
        mode=OrderRefundBatch.MODE_FULL,
        refund_method=OrderRefundBatch.METHOD_MANUAL,
        user=user,
        enqueue=False,
    )

    with (
        patch.object(bulk_refunds, 'sync_batch_progress', side_effect=DatabaseError('database unavailable')),
        pytest.raises(DatabaseError),
    ):
        process_bulk_refund_batch(event.pk, str(batch.pk))

    batch.refresh_from_db()
    assert batch.status == OrderRefundBatch.STATUS_FAILED
    assert batch.finished is not None


@pytest.mark.parametrize('batch_status', [OrderRefundBatch.STATUS_FAILED, OrderRefundBatch.STATUS_RUNNING])
def test_retry_recovers_processing_items_without_resending_refunds(event, user, batch_status):
    enable_refund_methods(event, 'manual')
    interrupted = create_paid_order(event, code='RETRY1', amount='40.00')
    queued = create_paid_order(event, code='RETRY2', amount='20.00')
    batch, _ = create_bulk_refund_batch(
        event=event, order_codes=[interrupted.code, queued.code], idempotency_key='recover-worker',
        mode=OrderRefundBatch.MODE_FULL, refund_method=OrderRefundBatch.METHOD_MANUAL, manual_state='done',
        user=user, enqueue=False,
    )
    with scope(event=event, organizer=event.organizer):
        settled, attempted, unattempted, local = [
            interrupted.refunds.create(
                provider=provider, state=state, amount=Decimal('10.00'), info_data=info,
                source=OrderRefund.REFUND_SOURCE_ADMIN,
            )
            for provider, state, info in (
                ('external', OrderRefund.REFUND_STATE_DONE, {}),
                ('external', OrderRefund.REFUND_STATE_CREATED, {}),
                ('external', OrderRefund.REFUND_STATE_CREATED, {'bulk_refund_unattempted': True}),
                ('manual', OrderRefund.REFUND_STATE_CREATED, {}),
            )
        ]
        batch.items.filter(order=interrupted).update(
            status=OrderRefundBatchItem.STATUS_PROCESSING,
            refund_ids=[settled.pk, attempted.pk, unattempted.pk, local.pk],
        )
        batch.status = batch_status
        batch.save(update_fields=['status'])

    assert process_bulk_refund_batch(event.pk, str(batch.pk)) == {'processed': 2, 'total': 2}
    batch.refresh_from_db()
    assert batch.status == OrderRefundBatch.STATUS_COMPLETED
    items = items_by_code(event, batch)
    assert items[interrupted.code].status == OrderRefundBatchItem.STATUS_FAILED
    assert items[interrupted.code].refunded_amount == Decimal('10.00')
    assert items[queued.code].status == OrderRefundBatchItem.STATUS_SUCCEEDED
    with scope(event=event, organizer=event.organizer):
        assert dict(interrupted.refunds.values_list('pk', 'state')) == {
            settled.pk: OrderRefund.REFUND_STATE_DONE,
            attempted.pk: OrderRefund.REFUND_STATE_CREATED,
            unattempted.pk: OrderRefund.REFUND_STATE_CANCELED,
            local.pk: OrderRefund.REFUND_STATE_CANCELED,
        }


def test_duplicate_delivery_does_not_take_over_a_live_batch(event, user):
    enable_refund_methods(event, 'manual')
    order = create_paid_order(event, code='LOCK01', amount='20.00')
    batch, _ = create_bulk_refund_batch(
        event=event, order_codes=[order.code], idempotency_key='live-worker',
        mode=OrderRefundBatch.MODE_FULL, refund_method=OrderRefundBatch.METHOD_MANUAL,
        user=user, enqueue=False,
    )
    batch.status = OrderRefundBatch.STATUS_RUNNING
    batch.save(update_fields=['status'])

    other_connection = connection.copy()
    try:
        with patch.object(bulk_refunds, 'connection', other_connection), bulk_refunds.batch_worker_lock(
            str(batch.pk)
        ) as acquired:
            assert acquired
            with patch.object(bulk_refunds, 'connection', connection):
                assert process_bulk_refund_batch(event.pk, str(batch.pk)) == {'processed': 0, 'total': 1}
                with patch.object(process_bulk_refund_batch, 'retry', side_effect=Retry) as retry:
                    with pytest.raises(Retry):
                        process_bulk_refund_batch.apply(args=(event.pk, str(batch.pk)), throw=True)
                    retry.assert_called_once()
    finally:
        other_connection.close()

    assert items_by_code(event, batch)[order.code].status == OrderRefundBatchItem.STATUS_QUEUED
    assert process_bulk_refund_batch(event.pk, str(batch.pk)) == {'processed': 1, 'total': 1}


@pytest.mark.parametrize('anonymized', [False, True])
def test_note_failure_preserves_refund_and_notification_uses_current_contact(event, user, anonymized):
    enable_refund_methods(event, 'giftcard')
    first = create_paid_order(event, code='NOTE01', amount='10.00', email='old@example.com')
    second = create_paid_order(event, code='NOTE02', amount='20.00')
    log_action = Order.log_action
    execute_refund = GiftCardPayment.execute_refund

    def fail_note(order, action, *args, **kwargs):
        if order.pk == first.pk and action == 'eventyay.event.order.refund.note':
            raise DatabaseError('note could not be inserted')
        return log_action(order, action, *args, **kwargs)

    def update_order_contact(provider, refund):
        execute_refund(provider, refund)
        if refund.order_id == first.pk:
            Order.objects.filter(pk=first.pk).update(email='current@example.com', is_anonymized=anonymized)

    mail.outbox.clear()
    with (
        patch.object(Order, 'log_action', autospec=True, side_effect=fail_note),
        patch.object(GiftCardPayment, 'execute_refund', autospec=True, side_effect=update_order_contact),
    ):
        batch = run_batch(
            event, user, [first.code, second.code], 'optional-note',
            refund_method=OrderRefundBatch.METHOD_GIFTCARD, internal_note='Refund approved', notify_attendee=True,
        )

    items = items_by_code(event, batch)
    assert items[first.code].status == OrderRefundBatchItem.STATUS_SUCCEEDED
    assert items[first.code].refunded_amount == Decimal('10.00')
    assert 'The internal note could not be saved.' in items[first.code].message
    assert items[second.code].status == OrderRefundBatchItem.STATUS_SUCCEEDED
    assert [email.to for email in mail.outbox] == ([] if anonymized else [['current@example.com']])


def test_reconciliation_reflects_refunds_changed_after_the_batch(organizer_client, event, user):
    enable_refund_methods(event, 'manual', 'giftcard', original=True)
    manual_order = create_paid_order(event, code='LATE01', amount='30.00')
    split_order = create_split_paid_order(event, code='SPLIT1', card_secret='SPLITCARD')
    batch = run_batch(
        event,
        user,
        [manual_order.code, split_order.code],
        'late-changes',
        refund_method=OrderRefundBatch.METHOD_AUTO,
        manual_fallback=True,
        manual_state='created',
    )
    items = items_by_code(event, batch)
    assert items['LATE01'].status == OrderRefundBatchItem.STATUS_PENDING
    assert items['SPLIT1'].status == OrderRefundBatchItem.STATUS_PENDING

    base = f'/control/event/{event.organizer.slug}/{event.slug}/orders'
    with scope(event=event, organizer=event.organizer):
        late_refund = manual_order.refunds.get()
        split_manual_refund = split_order.refunds.get(provider='manual')
    assert organizer_client.post(f'{base}/{manual_order.code}/refunds/{late_refund.pk}/done').status_code == 302
    assert (
        organizer_client.post(f'{base}/{split_order.code}/refunds/{split_manual_refund.pk}/cancel').status_code
        == 302
    )

    with scope(event=event, organizer=event.organizer):
        reconciled = {item.order.code: item for item in batch.items.select_related('order')}
        reconciled['LATE01'].refund_ids.append({})
        reconciled['LATE01'].save(update_fields=['refund_ids'])
        reconcile_bulk_refund_items(list(reconciled.values()))
        stored = {item.order.code: item for item in batch.items.select_related('order')}
    assert reconciled['LATE01'].status == OrderRefundBatchItem.STATUS_SUCCEEDED
    assert reconciled['LATE01'].refunded_amount == Decimal('30.00')
    # One part of the split refund was canceled, so the order was not refunded as requested.
    assert reconciled['SPLIT1'].status == OrderRefundBatchItem.STATUS_FAILED
    assert reconciled['SPLIT1'].refunded_amount == Decimal('20.00')
    assert stored['LATE01'].status == OrderRefundBatchItem.STATUS_SUCCEEDED
    assert stored['SPLIT1'].status == OrderRefundBatchItem.STATUS_FAILED


@pytest.mark.parametrize(
    ('amounts', 'target', 'fallback', 'expected'),
    [
        (('10.50', '10.50'), '20.00', False, [('giftcard', 10), ('giftcard', 10)]),
        (('10.50', '10.50'), '21.00', True, [('manual', 1), ('giftcard', 10), ('giftcard', 10)]),
        (('10.50', '10.50'), '21.00', False, []),
        (('10.00', '11.00'), '21.00', True, [('giftcard', 10), ('giftcard', 11)]),
    ],
)
def test_auto_refund_uses_only_currency_valid_legs(event, user, amounts, target, fallback, expected):
    event.currency = 'JPY'
    event.save(update_fields=['currency'])
    enable_refund_methods(event, 'manual', 'giftcard', original=True)
    first = event.organizer.issued_gift_cards.create(secret='JPYGC01', currency='JPY')
    second = event.organizer.issued_gift_cards.create(secret='JPYGC02', currency='JPY')
    order = create_paid_order(
        event, code='JPYSF1', amount=amounts[0], provider='giftcard', payment_info={'gift_card': first.pk}
    )
    with scope(event=event, organizer=event.organizer):
        order.total = Decimal('21.00')
        order.save(update_fields=['total'])
        order.payments.create(
            provider='giftcard', amount=Decimal(amounts[1]), state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            info_data={'gift_card': second.pk},
        )

    batch = run_batch(
        event, user, [order.code], 'jpy-split', mode=OrderRefundBatch.MODE_PARTIAL, partial_amount=Decimal(target),
        refund_method=OrderRefundBatch.METHOD_AUTO, manual_fallback=fallback,
    )
    with scope(event=event, organizer=event.organizer):
        assert list(order.refunds.order_by('amount').values_list('provider', 'amount')) == expected
    if not expected:
        assert items_by_code(event, batch)['JPYSF1'].status == OrderRefundBatchItem.STATUS_SKIPPED


def test_locked_creation_rejects_stale_preview_and_empty_selection(event, user):
    order = create_paid_order(event, code='PREV01', amount='100.00')
    options = {
        'event': event,
        'user': user,
        'idempotency_key': 'reviewed-preview',
        'mode': OrderRefundBatch.MODE_FULL,
        'refund_method': OrderRefundBatch.METHOD_MANUAL,
        'enqueue': False,
    }
    with pytest.raises(OrderError, match='No orders were selected'):
        create_bulk_refund_batch(order_codes=['  '], **options)

    with scope(event=event, organizer=event.organizer):
        refund = order.refunds.create(
            state=OrderRefund.REFUND_STATE_CREATED, source=OrderRefund.REFUND_SOURCE_ADMIN, amount=Decimal('80.00'),
        )
        snapshot = bulk_refund_selection_snapshot([order])
        refund.state = OrderRefund.REFUND_STATE_CANCELED
        refund.save(update_fields=['state'])

    with pytest.raises(OrderError, match='changed since you reviewed'):
        create_bulk_refund_batch(order_codes=[order.code], expected_snapshot=snapshot, **options)
    with scope(event=event, organizer=event.organizer):
        assert not OrderRefundBatch.objects.filter(event=event).exists()
        current_snapshot = bulk_refund_selection_snapshot([order])

    batch, created = create_bulk_refund_batch(order_codes=[order.code], expected_snapshot=current_snapshot, **options)
    assert created
    assert items_by_code(event, batch)['PREV01'].requested_amount == Decimal('100.00')
    replay, created = create_bulk_refund_batch(order_codes=[order.code], expected_snapshot=snapshot, **options)
    assert not created
    assert replay.pk == batch.pk


def test_unpaid_orders_are_skipped(event, user):
    enable_refund_methods(event, 'manual')
    order = create_unpaid_order(event, code='UNPAID')

    batch = run_batch(event, user, [order.code], 'unpaid', refund_method=OrderRefundBatch.METHOD_MANUAL)

    item = items_by_code(event, batch)['UNPAID']
    assert item.status == OrderRefundBatchItem.STATUS_SKIPPED
    assert item.message == 'No refundable balance remaining.'


@pytest.mark.parametrize('processed,expected', [(0, 0), (199, 99), (200, 99)])
def test_progress_only_reaches_100_percent_when_every_order_is_processed(processed, expected):
    batch = OrderRefundBatch(status=OrderRefundBatch.STATUS_RUNNING, total_orders=200, processed_orders=processed)
    assert batch.progress_percent == expected


def test_audit_log_uses_count_aware_wording(event):
    def display(data):
        entry = LogEntry(event=event, action_type='eventyay.event.orders.bulk_refund.started', data=data)
        with scope(event=event, organizer=event.organizer):
            return eventyaycontrol_logentry_display(event, entry)

    assert display('{"order_count": 1}') == 'A bulk refund batch was started for 1 order.'
    assert display('{"order_count": 3}') == 'A bulk refund batch was started for 3 orders.'
    assert display('{}') == 'A bulk refund batch was started.'
    assert display('null') == 'A bulk refund batch was started.'


@pytest.mark.parametrize(
    'action,initial_state',
    [('cancel', OrderRefund.REFUND_STATE_DONE), ('done', OrderRefund.REFUND_STATE_CANCELED)],
)
def test_refund_views_recheck_the_state_before_changing_it(organizer_client, event, action, initial_state):
    order = create_paid_order(event, code='VIEW01', amount='20.00')
    with scope(event=event, organizer=event.organizer):
        refund = order.refunds.create(
            provider='manual', amount=Decimal('20.00'), state=initial_state, source=OrderRefund.REFUND_SOURCE_ADMIN
        )

    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{order.code}/refunds/{refund.pk}/{action}'
    response = organizer_client.post(url, follow=True)

    assert response.status_code == 200
    assert 'alert-danger' in response.content.decode()
    refund.refresh_from_db()
    assert refund.state == initial_state


def test_gift_card_refund_requires_a_credit_in_control_and_api(organizer_client, event, team):
    order = create_paid_order(event, code='CREDIT', amount='20.00')
    card = event.organizer.issued_gift_cards.create(secret='CHECKCARD', currency=event.currency)
    token = TeamAPIToken.objects.create(team=team, name='Refund actions')

    with scope(event=event, organizer=event.organizer):
        refund = order.refunds.create(
            provider='giftcard', amount=Decimal('20.00'), state=OrderRefund.REFUND_STATE_CREATED,
            source=OrderRefund.REFUND_SOURCE_ADMIN,
            info_data={'gift_card': card.pk, OrderRefund.GIFT_CARD_PROVIDER_MANAGED: True},
        )

    control_url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{order.code}/refunds/{refund.pk}/done'
    api_url = (
        f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/{order.pk}'
        f'/refunds/{refund.local_id}/done/'
    )
    base_url = f'/control/event/{event.organizer.slug}/{event.slug}/orders'
    for url in (f'{base_url}/{order.code}/', f'{base_url}/refunds/'):
        page = organizer_client.get(url, follow=True)
        assert page.status_code == 200
        assert f'/refunds/{refund.pk}/cancel'.encode() in page.content
        assert f'/refunds/{refund.pk}/done'.encode() not in page.content
    response = organizer_client.post(control_url, follow=True)
    assert 'alert-danger' in response.content.decode()
    assert organizer_client.post(api_url, HTTP_AUTHORIZATION=f'Token {token.token}').status_code == 400

    with scope(event=event, organizer=event.organizer):
        refund.refresh_from_db()
        assert refund.state == OrderRefund.REFUND_STATE_CREATED
        assert not refund.has_gift_card_credit()
        provider = GiftCardPayment(event)
        provider.execute_refund(refund)
        provider.execute_refund(refund)
        assert refund.state == OrderRefund.REFUND_STATE_DONE
        assert refund.gift_card_transactions.count() == 1


def test_canceling_a_gift_card_reservation_does_not_issue_a_card(event, user):
    enable_refund_methods(event, 'giftcard')
    order = create_paid_order(event, code='GCCAN1', amount='20.00')
    execute_refund = bulk_refunds.execute_refund

    def cancel_before_provider(ev, batch, current_order, refund, current_user):
        OrderRefund.objects.filter(pk=refund.pk).update(state=OrderRefund.REFUND_STATE_CANCELED)
        return execute_refund(ev, batch, current_order, refund, current_user)

    with patch.object(bulk_refunds, 'execute_refund', side_effect=cancel_before_provider):
        batch = run_batch(
            event, user, [order.code], 'canceled-gift-card', refund_method=OrderRefundBatch.METHOD_GIFTCARD,
            order_action=OrderRefundBatch.ACTION_MARK_REFUNDED,
        )

    item = items_by_code(event, batch)[order.code]
    assert item.status == OrderRefundBatchItem.STATUS_FAILED
    assert 'canceled before execution' in item.message
    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
        assert order.status == Order.STATUS_PAID
        assert order.refunds.get().state == OrderRefund.REFUND_STATE_CANCELED
        assert not event.organizer.issued_gift_cards.exists()


def test_api_can_complete_a_recorded_gift_card_refund(organizer_client, event, team):
    enable_refund_methods(event, 'giftcard')
    order = create_paid_order(event, code='RECGC1', amount='20.00')
    token = TeamAPIToken.objects.create(team=team, name='Refund actions')
    url = f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/{order.pk}/refunds/'
    auth = {'HTTP_AUTHORIZATION': f'Token {token.token}'}
    recorded = organizer_client.post(
        url, {'provider': 'giftcard', 'amount': '20.00', 'state': 'created', 'source': 'admin'},
        content_type='application/json', **auth,
    )
    assert recorded.status_code == 201
    response = organizer_client.post(f'{url}1/done/', **auth)
    assert response.status_code == 200
    assert response.json()['state'] == OrderRefund.REFUND_STATE_DONE


@pytest.mark.parametrize('before_credit', [False, True])
def test_payment_refund_api_respects_bulk_order_reservations(organizer_client, event, user, team, before_credit):
    enable_refund_methods(event, 'giftcard', original=True)
    card = event.organizer.issued_gift_cards.create(secret='APIORDER', currency=event.currency)
    order = create_paid_order(
        event, code='APIRS1', amount='20.00', provider='giftcard', payment_info={'gift_card': card.pk},
    )
    token = TeamAPIToken.objects.create(team=team, name='Payment refund')
    url = f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/{order.pk}/payments/1/refund/'

    def assert_api_rejected():
        response = organizer_client.post(url, {'amount': '20.00'}, HTTP_AUTHORIZATION=f'Token {token.token}')
        assert response.status_code == 400
        assert 'only 0.00' in str(response.json())

    execute = bulk_refunds.execute_refund

    def execute_with_competing_api(event, batch, order, refund, user):
        if before_credit:
            refund.refresh_from_db()
            assert refund.state == OrderRefund.REFUND_STATE_CREATED
            assert not refund.has_gift_card_credit()
            assert_api_rejected()
        return execute(event, batch, order, refund, user)

    with patch.object(bulk_refunds, 'execute_refund', side_effect=execute_with_competing_api):
        run_batch(event, user, [order.code], 'api-limit', refund_method=OrderRefundBatch.METHOD_GIFTCARD)

    if not before_credit:
        with scope(event=event, organizer=event.organizer):
            refund = order.refunds.get()
            assert refund.state == OrderRefund.REFUND_STATE_DONE
            assert refund.has_gift_card_credit()
        assert_api_rejected()
    with scope(event=event, organizer=event.organizer):
        assert order.refunds.count() == 1


def test_notification_broker_failure_does_not_stop_the_batch(event, user):
    enable_refund_methods(event, 'manual')
    first = create_paid_order(event, code='MAIL01', amount='10.00', email='first@example.com')
    second = create_paid_order(event, code='MAIL02', amount='20.00')
    with patch('eventyay.base.services.mail.chain', side_effect=KombuOperationalError('mail broker unavailable')):
        batch = run_batch(
            event, user, [first.code, second.code], 'notify-broker',
            refund_method=OrderRefundBatch.METHOD_MANUAL, manual_state='done', notify_attendee=True,
        )
    items = items_by_code(event, batch)
    assert items[first.code].status == items[second.code].status == OrderRefundBatchItem.STATUS_SUCCEEDED
    assert 'notification could not be queued' in items[first.code].message


@pytest.mark.parametrize('email, anonymized, delivered', [
    ('old@example.com', False, True),
    ('new@example.com', False, False),
    ('old@example.com', True, False),
])
def test_code_bearing_refund_mail_checks_the_recipient_at_delivery(event, email, anonymized, delivered):
    order = create_paid_order(event, code='MAIL03', amount='10.00', email='old@example.com')
    with (
        scope(event=event, organizer=event.organizer),
        patch.object(mail_send_task, 'si', wraps=mail_send_task.si) as signature,
        patch('eventyay.base.services.mail.chain'),
    ):
        order.send_mail('Refund update', LazyI18nString('Gift card code'), require_current_order_email=True)
        payload = signature.call_args.kwargs
        assert payload['require_current_order_email'] is True
        Order.objects.filter(pk=order.pk).update(email=email, is_anonymized=anonymized)

    mail.outbox.clear()
    mail_send_task(**payload)
    assert bool(mail.outbox) is delivered
    with scope(event=event, organizer=event.organizer):
        logs = list(order.all_logentries().order_by('pk').values_list('action_type', 'data'))
    assert [action for action, _ in logs] == [
        'eventyay.event.order.email.refund_queued',
        'eventyay.event.order.email.refund_sent' if delivered else 'eventyay.event.order.email.refund_suppressed',
    ]
    assert all('Gift card code' not in (data or '') for _, data in logs)


@pytest.mark.parametrize('status_code, sent', [(202, True), (302, False)])
def test_sendgrid_refund_mail_logs_only_accepted_messages(event, status_code, sent):
    order = create_paid_order(event, code='MAILSG', amount='10.00', email='attendee@example.com')
    with (
        patch.object(Event, 'get_mail_backend', return_value=SendGridEmail(api_key='test-key')),
        patch('eventyay.base.email.SendGridAPIClient') as client,
    ):
        send = client.return_value.send
        send.return_value.status_code = status_code
        mail_send_task(
            to=[order.email],
            subject='Refund update',
            body='Gift card code',
            html=None,
            sender='orders@example.com',
            event=event.pk,
            order=order.pk,
            require_current_order_email=True,
        )

    send.assert_called_once()
    with scope(event=event, organizer=event.organizer):
        assert order.all_logentries().filter(action_type='eventyay.event.order.email.refund_sent').exists() is sent


def test_ordinary_order_mail_uses_legacy_task_signature(event):
    order = create_paid_order(event, code='MAIL04', amount='10.00', email='attendee@example.com')
    with (
        scope(event=event, organizer=event.organizer),
        patch.object(mail_send_task, 'si', wraps=mail_send_task.si) as signature,
        patch('eventyay.base.services.mail.chain'),
    ):
        order.send_mail('Order update', LazyI18nString('Order details'))
    assert 'require_current_order_email' not in signature.call_args.kwargs


@pytest.mark.parametrize('split', [False, True])
def test_retry_finishes_order_action_without_issuing_a_second_gift_card(event, user, split):
    enable_refund_methods(event, 'giftcard', 'manual', original=True)
    if split:
        order = create_split_paid_order(event, code='ACT001', card_secret='ACTCARD1')
        method = OrderRefundBatch.METHOD_AUTO
        status = OrderRefundBatchItem.STATUS_PENDING
    else:
        order = create_paid_order(event, code='ACT001', amount='20.00')
        method = OrderRefundBatch.METHOD_GIFTCARD
        status = OrderRefundBatchItem.STATUS_SUCCEEDED
    batch, _ = create_bulk_refund_batch(
        event=event, order_codes=[order.code], idempotency_key='retry-action',
        mode=OrderRefundBatch.MODE_FULL, refund_method=method, manual_fallback=split,
        order_action=OrderRefundBatch.ACTION_MARK_REFUNDED, user=user, enqueue=False,
    )

    save_item = OrderRefundBatchItem.save

    def interrupt_after_order_action(item, *args, **kwargs):
        if item.status == status:
            raise RuntimeError('interrupted before the item checkpoint')
        return save_item(item, *args, **kwargs)

    with patch.object(OrderRefundBatchItem, 'save', interrupt_after_order_action), pytest.raises(RuntimeError):
        process_bulk_refund_batch(event.pk, str(batch.pk))

    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
        assert order.status == Order.STATUS_PAID
        assert order.refunds.get(provider='giftcard').state == OrderRefund.REFUND_STATE_DONE
    assert items_by_code(event, batch)[order.code].status == OrderRefundBatchItem.STATUS_PROCESSING

    process_bulk_refund_batch(event.pk, str(batch.pk))
    process_bulk_refund_batch(event.pk, str(batch.pk))
    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
        assert order.status == Order.STATUS_CANCELED
        assert order.refunds.get(provider='giftcard').gift_card_transactions.count() == 1
        if split:
            manual = order.refunds.get(provider='manual')
            assert manual.state == OrderRefund.REFUND_STATE_CREATED
            assert manual.amount == Decimal('10.00')
    assert items_by_code(event, batch)[order.code].status == status



def test_reconcile_copies_failure_message_from_locked_item(event, user):
    order = create_unpaid_order(event, code='MSG001')
    batch, _ = create_bulk_refund_batch(
        event=event, order_codes=[order.code], idempotency_key='reconcile-message',
        mode=OrderRefundBatch.MODE_FULL, refund_method=OrderRefundBatch.METHOD_MANUAL,
        user=user, enqueue=False,
    )
    with scope(event=event, organizer=event.organizer):
        stale_item = batch.items.get()
        assert not stale_item.message
        batch.items.update(status=OrderRefundBatchItem.STATUS_FAILED, message='The provider declined the refund.')
        reconcile_bulk_refund_items([stale_item])
    assert stale_item.status == OrderRefundBatchItem.STATUS_FAILED
    assert stale_item.message == 'The provider declined the refund.'


def test_test_order_deleted_before_notification_does_not_stop_batch(event, user):
    enable_refund_methods(event, 'manual')
    deleted = create_paid_order(event, code='DELML1', amount='10.00', email='deleted@example.com')
    remaining = create_paid_order(event, code='DELML2', amount='20.00', email='remaining@example.com')
    with scope(event=event, organizer=event.organizer):
        deleted.testmode = True
        deleted.save(update_fields=['testmode'])

    refresh = Order.refresh_from_db

    def delete_before_notification(order, *args, **kwargs):
        if order.pk == deleted.pk and kwargs.get('fields') == ['email', 'is_anonymized', 'locale']:
            Order.objects.get(pk=order.pk).gracefully_delete()
        return refresh(order, *args, **kwargs)

    mail.outbox.clear()
    with patch.object(Order, 'refresh_from_db', delete_before_notification):
        batch = run_batch(
            event, user, [deleted.code, remaining.code], 'deleted-before-notify',
            refund_method=OrderRefundBatch.METHOD_MANUAL, manual_state='done', notify_attendee=True,
        )
    assert batch.status == OrderRefundBatch.STATUS_COMPLETED
    assert items_by_code(event, batch)[remaining.code].status == OrderRefundBatchItem.STATUS_SUCCEEDED
    assert [message.to for message in mail.outbox] == [['remaining@example.com']]
