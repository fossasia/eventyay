import hashlib
import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from decimal import ROUND_DOWN, Decimal
from uuid import UUID

from celery.exceptions import BackendError
from django.conf import settings
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.db.models import Count, F, Q
from django.utils.timezone import now
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django_scopes import scope
from i18nfield.strings import LazyI18nString
from kombu.exceptions import KombuError
from redis.exceptions import RedisError

from eventyay.base.decimal import round_decimal
from eventyay.base.email import get_email_context
from eventyay.base.i18n import language
from eventyay.base.models import (
    Event,
    Order,
    OrderPayment,
    OrderRefund,
    OrderRefundBatch,
    OrderRefundBatchItem,
    User,
)
from eventyay.base.payment import PaymentException
from eventyay.base.services.locking import LockTimeoutException
from eventyay.base.services.mail import SendMailException
from eventyay.base.services.orders import OrderError, mark_order_refunded
from eventyay.base.services.tasks import ProfiledEventTask
from eventyay.base.templatetags.money import money_filter
from eventyay.celery_app import app
from eventyay.helpers.database import OF_SELF


logger = logging.getLogger(__name__)

_BROKER_PUBLISH_ERRORS = (KombuError, RedisError, ConnectionError, TimeoutError, OSError)
# Refund providers whose execution is a purely local database change.
_LOCAL_REFUND_PROVIDERS = frozenset({'manual', 'giftcard'})
_RESULT_BACKEND_ERRORS = (BackendError, KombuError, RedisError, ConnectionError, TimeoutError, OSError)


def format_revision(entries: Sequence[tuple[int, str, Decimal]]) -> str:
    payload = ';'.join(f'{pk}:{state}:{amount}' for pk, state, amount in entries)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def order_refund_revision(order: Order) -> str:
    entries = list(order.refunds.order_by('pk').values_list('pk', 'state', 'amount'))
    return format_revision(entries)


def prefetched_order_refund_revision(order: Order) -> str:
    entries = sorted(
        ((r.pk, r.state, r.amount) for r in order.refunds.all()),
        key=lambda item: item[0],
    )
    return format_revision(entries)


def prefetched_order_refund_sum(order: Order) -> Decimal:
    payment_sum = sum(
        (
            p.amount
            for p in order.payments.all()
            if p.state in (OrderPayment.PAYMENT_STATE_CONFIRMED, OrderPayment.PAYMENT_STATE_REFUNDED)
        ),
        Decimal('0.00'),
    )
    refund_sum = sum(
        (
            r.amount
            for r in order.refunds.all()
            if r.state
            in (
                OrderRefund.REFUND_STATE_DONE,
                OrderRefund.REFUND_STATE_TRANSIT,
                OrderRefund.REFUND_STATE_CREATED,
            )
        ),
        Decimal('0.00'),
    )
    return payment_sum - refund_sum


def bulk_refund_selection_snapshot(orders: Sequence[Order]) -> str:
    """Bind a preview to its order codes, available balances, and refund histories."""
    payload = ';'.join(
        f'{order.code}:{prefetched_order_refund_sum(order)}:{prefetched_order_refund_revision(order)}'
        for order in sorted(orders, key=lambda order: order.code)
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


def cap_to_currency(amount: Decimal, cap: Decimal, currency: str) -> Decimal:
    """Round ``amount`` to ``currency`` places without exceeding the largest currency-valid value <= ``cap``."""
    if amount <= Decimal('0.00') or cap <= Decimal('0.00'):
        return Decimal('0.00')
    places = settings.CURRENCY_PLACES.get(currency, 2)
    quantum = Decimal('1') / (Decimal('10') ** places)
    max_valid = Decimal(cap).quantize(quantum, rounding=ROUND_DOWN)
    if max_valid <= Decimal('0.00'):
        return Decimal('0.00')
    return min(round_decimal(amount, currency), max_valid)


def allowed_bulk_refund_methods(event: Event) -> dict[str, bool]:
    allow_giftcard = event.allows_refund('giftcard')
    allow_manual = event.allows_refund('manual')
    allow_auto = bool(
        event.settings.refund_original_method
        or (
            event.settings.refund_specific_methods
            and ({'stripe', 'giftcard'} & set(event.settings.refund_methods or ()))
        )
    )
    return {
        OrderRefundBatch.METHOD_AUTO: allow_auto,
        OrderRefundBatch.METHOD_GIFTCARD: allow_giftcard,
        OrderRefundBatch.METHOD_MANUAL: allow_manual,
    }


def compute_order_refund_amount(
    order: Order,
    mode: str,
    currency: str,
    *,
    partial_amount: Decimal | None = None,
    percentage: Decimal | None = None,
    available_amount: Decimal | None = None,
) -> Decimal:
    available = available_amount if available_amount is not None else order.payment_refund_sum
    if available <= Decimal('0.00'):
        return Decimal('0.00')
    if mode == OrderRefundBatch.MODE_FULL:
        return cap_to_currency(available, available, currency)
    if mode == OrderRefundBatch.MODE_PERCENTAGE:
        if percentage is None or percentage <= Decimal('0.00'):
            return Decimal('0.00')
        return cap_to_currency(available * percentage / Decimal('100.00'), available, currency)
    if mode == OrderRefundBatch.MODE_PARTIAL:
        if partial_amount is None or partial_amount <= Decimal('0.00'):
            return Decimal('0.00')
        return cap_to_currency(partial_amount, available, currency)
    return Decimal('0.00')


def build_auto_proposals(
    event: Event, order: Order, target_amount: Decimal
) -> tuple[dict[OrderPayment, Decimal], Decimal]:
    confirmed_payments = list(order.payments.filter(state=OrderPayment.PAYMENT_STATE_CONFIRMED))
    raw_proposals = order.propose_auto_refunds(target_amount, payments=confirmed_payments, currency_precision=True)
    validated: dict[OrderPayment, Decimal] = {}
    for payment, value in raw_proposals.items():
        if value <= Decimal('0.00') or value != round_decimal(value, event.currency):
            continue
        if not event.allows_refund(payment.provider, original=True):
            continue
        if value > payment.available_amount:
            continue
        if value != payment.amount and not payment.partial_refund_possible:
            continue
        validated[payment] = value
    auto_sum = sum(validated.values(), Decimal('0.00'))
    # Unrounded shortfall: rounding here could hide an uncovered amount in low-precision currencies.
    return validated, max(Decimal('0.00'), target_amount - auto_sum)


def item_refund_ids(item: OrderRefundBatchItem) -> list[int]:
    if not isinstance(item.refund_ids, list):
        return []
    return [pk for pk in item.refund_ids if type(pk) is int]


@transaction.atomic
def reconcile_bulk_refund_items(items: Sequence[OrderRefundBatchItem]) -> None:
    """
    Refresh refunded amounts and outcomes of processed batch items from the live state of their refunds,
    so refunds completed or canceled after batch execution are reflected. ``CREATED`` refunds stay pending.
    Sets ``pending_amount`` on each item for display.
    """
    for item in items:
        item.pending_amount = Decimal('0.00')
    locked_items = {
        item.pk: item
        for item in OrderRefundBatchItem.objects.select_for_update(of=OF_SELF)
        .filter(pk__in=[item.pk for item in items])
        .only('status', 'message', 'refunded_amount', 'refund_ids')
        .order_by('pk')
    }
    ids_by_item = [(item, item_refund_ids(locked_items[item.pk])) for item in items if item.pk in locked_items]
    refund_ids = {pk for _, ids in ids_by_item for pk in ids}
    states = {
        pk: (state, amount)
        for pk, state, amount in OrderRefund.objects.filter(pk__in=refund_ids).values_list('pk', 'state', 'amount')
    }
    for item, ids in ids_by_item:
        locked = locked_items[item.pk]
        item.status = locked.status
        item.message = locked.message
        item.refunded_amount = locked.refunded_amount
        if item.status in (OrderRefundBatchItem.STATUS_QUEUED, OrderRefundBatchItem.STATUS_PROCESSING):
            continue
        live = [states[pk] for pk in ids if pk in states]
        if not live:
            continue
        refunded = sum(
            (amount for state, amount in live
             if state in (OrderRefund.REFUND_STATE_DONE, OrderRefund.REFUND_STATE_TRANSIT)),
            Decimal('0.00'),
        )
        item.pending_amount = sum(
            (amount for state, amount in live if state == OrderRefund.REFUND_STATE_CREATED),
            Decimal('0.00'),
        )
        status = item.status
        if status in (OrderRefundBatchItem.STATUS_PENDING, OrderRefundBatchItem.STATUS_SUCCEEDED):
            live_states = {state for state, _amount in live}
            # Same precedence as batch execution: any failed or canceled refund fails the item.
            if live_states & {OrderRefund.REFUND_STATE_FAILED, OrderRefund.REFUND_STATE_CANCELED}:
                status = OrderRefundBatchItem.STATUS_FAILED
            elif live_states & {OrderRefund.REFUND_STATE_CREATED, OrderRefund.REFUND_STATE_TRANSIT}:
                status = OrderRefundBatchItem.STATUS_PENDING
            elif live_states == {OrderRefund.REFUND_STATE_DONE}:
                status = OrderRefundBatchItem.STATUS_SUCCEEDED
            else:
                status = OrderRefundBatchItem.STATUS_FAILED
        if refunded != item.refunded_amount or status != item.status:
            item.refunded_amount = refunded
            item.status = status
            OrderRefundBatchItem.objects.filter(pk=item.pk).update(refunded_amount=refunded, status=status)


def dispatch_bulk_refund_batch(event: Event, batch: OrderRefundBatch, *, retry_failed: bool = False) -> bool:
    """
    Publish the Celery task for ``batch`` if it is still pending and not yet durably marked dispatched.
    Returns ``True`` when dispatched (or already dispatched/finished), ``False`` when broker publication failed.
    """
    with scope(organizer=event.organizer, event=event):
        if retry_failed:
            OrderRefundBatch.objects.filter(
                pk=batch.pk,
                status=OrderRefundBatch.STATUS_FAILED,
                items__status__in=(OrderRefundBatchItem.STATUS_QUEUED, OrderRefundBatchItem.STATUS_PROCESSING),
            ).update(status=OrderRefundBatch.STATUS_PENDING, dispatched_at=None, finished=None)
        batch.refresh_from_db(fields=['status', 'dispatched_at'])
        if batch.status != OrderRefundBatch.STATUS_PENDING or batch.dispatched_at is not None:
            return True

    try:
        process_bulk_refund_batch.apply_async(args=(event.pk, str(batch.pk)))
    except _BROKER_PUBLISH_ERRORS:
        logger.exception('Failed to enqueue bulk refund batch %s for event %s', batch.pk, event.pk)
        return False

    with scope(organizer=event.organizer, event=event):
        OrderRefundBatch.objects.filter(pk=batch.pk, dispatched_at__isnull=True).update(dispatched_at=now())
        batch.refresh_from_db(fields=['status', 'dispatched_at', 'processed_orders', 'finished'])
    return True


def create_bulk_refund_batch(
    *,
    event: Event,
    order_codes: Sequence[str],
    idempotency_key: str,
    mode: str,
    refund_method: str,
    order_action: str = OrderRefundBatch.ACTION_DO_NOTHING,
    partial_amount: Decimal | None = None,
    percentage: Decimal | None = None,
    manual_fallback: bool = False,
    manual_state: str = 'created',
    comment: str = '',
    internal_note: str = '',
    notify_attendee: bool = False,
    user: User | None = None,
    enqueue: bool = True,
    expected_snapshot: str | None = None,
) -> tuple[OrderRefundBatch, bool]:
    normalized_codes = list(dict.fromkeys(code.strip().upper() for code in order_codes if code.strip()))
    if not normalized_codes:
        raise OrderError(_('No orders were selected for bulk refund.'))

    with scope(organizer=event.organizer, event=event):
        existing = OrderRefundBatch.objects.filter(event=event, idempotency_key=idempotency_key).first()
        if existing is not None:
            if enqueue and existing.status == OrderRefundBatch.STATUS_PENDING and existing.dispatched_at is None:
                dispatch_bulk_refund_batch(event, existing)
            return existing, False

        try:
            with transaction.atomic():
                # Lock the selection so no selected order can disappear while its batch item is created.
                orders_by_code = {
                    order.code: order
                    for order in event.orders.select_for_update(of=OF_SELF)
                    .filter(code__in=normalized_codes)
                    .prefetch_related('payments', 'refunds')
                }
                missing_codes = [code for code in normalized_codes if code not in orders_by_code]
                if missing_codes:
                    raise OrderError(
                        _('These orders do not exist anymore: %(codes)s') % {'codes': ', '.join(missing_codes)}
                    )
                ordered_orders = [orders_by_code[code] for code in normalized_codes]
                if (
                    expected_snapshot is not None
                    and bulk_refund_selection_snapshot(ordered_orders) != expected_snapshot
                ):
                    raise OrderError(
                        _(
                            'The selected orders changed since you reviewed them. '
                            'Check the updated preview and confirm again.'
                        )
                    )

                batch = OrderRefundBatch.objects.create(
                    event=event,
                    user=user,
                    idempotency_key=idempotency_key,
                    status=OrderRefundBatch.STATUS_PENDING,
                    mode=mode,
                    partial_amount=partial_amount if mode == OrderRefundBatch.MODE_PARTIAL else None,
                    percentage=percentage if mode == OrderRefundBatch.MODE_PERCENTAGE else None,
                    refund_method=refund_method,
                    manual_fallback=manual_fallback,
                    manual_state=manual_state if manual_state in ('created', 'done') else 'created',
                    order_action=order_action,
                    comment=comment.strip(),
                    internal_note=internal_note.strip(),
                    notify_attendee=notify_attendee,
                    total_orders=len(ordered_orders),
                    processed_orders=0,
                )

                items = [
                    OrderRefundBatchItem(
                        batch=batch,
                        order=order,
                        status=OrderRefundBatchItem.STATUS_QUEUED,
                        requested_amount=compute_order_refund_amount(
                            order,
                            mode,
                            event.currency,
                            partial_amount=partial_amount,
                            percentage=percentage,
                            available_amount=prefetched_order_refund_sum(order),
                        ),
                        order_revision=prefetched_order_refund_revision(order),
                    )
                    for order in ordered_orders
                ]
                OrderRefundBatchItem.objects.bulk_create(items)

                event.log_action(
                    'eventyay.event.orders.bulk_refund.started',
                    data={
                        'batch_id': str(batch.pk),
                        'order_count': len(items),
                        'mode': mode,
                        'refund_method': refund_method,
                    },
                    user=user,
                )
        except (IntegrityError, OrderError):
            existing = OrderRefundBatch.objects.filter(event=event, idempotency_key=idempotency_key).first()
            if existing is None:
                raise
            if enqueue and existing.status == OrderRefundBatch.STATUS_PENDING and existing.dispatched_at is None:
                dispatch_bulk_refund_batch(event, existing)
            return existing, False

    if enqueue:
        dispatch_bulk_refund_batch(event, batch)
    return batch, True


def mark_item_skipped(item: OrderRefundBatchItem, message: str) -> OrderRefundBatchItem:
    item.status = OrderRefundBatchItem.STATUS_SKIPPED
    item.refunded_amount = Decimal('0.00')
    item.message = message
    item.processed_at = now()
    item.save(update_fields=['status', 'refunded_amount', 'message', 'processed_at'])
    return item


def send_attendee_refund_notification(
    order: Order,
    successful_refunds: Sequence[OrderRefund],
    user: User | None,
) -> None:
    if order.is_anonymized or not order.email or not successful_refunds:
        return
    with language(order.locale, order.event.settings.region):
        lines = []
        contains_code = False
        for refund in successful_refunds:
            line = f'{money_filter(refund.amount, order.event.currency)} — {refund.get_state_display()}'
            is_new_giftcard = refund.provider == 'giftcard' and refund.payment_id is None
            gift_card_code = refund.info_data.get('gift_card_code') if is_new_giftcard else None
            if gift_card_code:
                contains_code = True
                line = f'{line} ({gettext("Gift card")}: {gift_card_code})'
            lines.append(line)
        context = get_email_context(event=order.event, order=order)
        context['refund_summary'] = '\n'.join(lines)
        order.send_mail(
            gettext('Refund update for order %(code)s') % {'code': order.code},
            LazyI18nString(gettext('Refund status for order {code}:') + '\n{refund_summary}'),
            context=context,
            user=user,
            require_current_order_email=contains_code,
        )


def safe_update_task_progress(task, value: float) -> None:
    if task.request.called_directly:
        return
    try:
        task.update_state(state='PROGRESS', meta={'value': value})
    except _RESULT_BACKEND_ERRORS as exc:
        logger.warning('Could not store bulk refund task progress (%s): %s', value, exc)


def abort_interrupted_item(
    item: OrderRefundBatchItem,
    order: Order,
    unattempted: Sequence[OrderRefund],
    user: User | None,
    *,
    preserve_settled: bool = False,
) -> None:
    """
    Cancel refunds that were never sent to a provider, so they stop reserving the order balance, and fail
    the item. A refund whose provider call was interrupted keeps its state: the provider may have executed it.
    """
    canceled: list[OrderRefund] = []
    with transaction.atomic():
        if preserve_settled and refunds_cover_item(
            item, list(order.refunds.filter(pk__in=item_refund_ids(item))),
            allow_pending_manual=item.batch.manual_state == 'created',
        ):
            return
        for refund in unattempted:
            if OrderRefund.objects.filter(pk=refund.pk, state=OrderRefund.REFUND_STATE_CREATED).update(
                state=OrderRefund.REFUND_STATE_CANCELED
            ):
                canceled.append(refund)
        refunded_amount = sum(
            order.refunds.filter(
                pk__in=item_refund_ids(item),
                state__in=(OrderRefund.REFUND_STATE_DONE, OrderRefund.REFUND_STATE_TRANSIT),
            ).values_list('amount', flat=True),
            Decimal('0.00'),
        )
        OrderRefundBatchItem.objects.filter(pk=item.pk, status=OrderRefundBatchItem.STATUS_PROCESSING).update(
            status=OrderRefundBatchItem.STATUS_FAILED,
            refunded_amount=refunded_amount,
            message=str(_('Refund processing was interrupted by an unexpected error.')),
            processed_at=now(),
        )
    # Audit entries are written after the cleanup committed, so a failed log write cannot undo it.
    for refund in canceled:
        try:
            order.log_action(
                'eventyay.event.order.refund.canceled',
                {'local_id': refund.local_id, 'provider': refund.provider},
                user=user,
            )
        except DatabaseError:
            logger.exception('Could not log cancellation of refund %s of order %s', refund.local_id, order.code)


def complete_manual_refund(refund: OrderRefund, user: User | None) -> bool:
    """Mark a manual refund as done unless it was changed meanwhile, e.g. canceled by an organizer."""
    with transaction.atomic():
        locked = OrderRefund.objects.select_for_update(of=OF_SELF).get(pk=refund.pk)
        if locked.state != OrderRefund.REFUND_STATE_CREATED:
            return False
        locked.done(user=user)
    return True


def execute_refund(
    event: Event,
    batch: OrderRefundBatch,
    order: Order,
    refund: OrderRefund,
    user: User | None,
) -> tuple[str, str]:
    """Execute one refund and return ``(error_message, status_note)``, exactly one of which is set."""
    if refund.provider == 'manual':
        if batch.manual_state != 'done':
            return '', str(_('Manual refund created (pending).'))
        if not complete_manual_refund(refund, user):
            return str(_('The refund was changed by someone else before it could be completed.')), ''
        return '', str(_('Manual refund marked as done.'))

    provider = refund.payment_provider
    if provider is None:
        refund.state = OrderRefund.REFUND_STATE_FAILED
        refund.save(update_fields=['state'])
        order.log_action(
            'eventyay.event.order.refund.failed',
            {'local_id': refund.local_id, 'provider': refund.provider, 'error_code': 'missing_provider'},
            user=user,
        )
        return str(_('Payment provider is unavailable.')), ''

    is_new_giftcard = refund.provider == 'giftcard' and refund.payment_id is None
    try:
        if is_new_giftcard:
            with transaction.atomic():
                refund.refresh_from_db(from_queryset=OrderRefund.objects.select_for_update(of=OF_SELF))
                if refund.state == OrderRefund.REFUND_STATE_CREATED and not refund.info_data.get('gift_card'):
                    giftcard = event.organizer.issued_gift_cards.create(
                        expires=event.organizer.default_gift_card_expiry,
                        currency=event.currency,
                        testmode=order.testmode,
                    )
                    giftcard.log_action('eventyay.giftcards.created', user=user, data={})
                    info = dict(refund.info_data)
                    info['gift_card'] = giftcard.pk
                    refund.info_data = info
                    refund.save(update_fields=['info'])
                provider.execute_refund(refund)
        else:
            provider.execute_refund(refund)
    except PaymentException:
        OrderRefund.objects.filter(pk=refund.pk, state=OrderRefund.REFUND_STATE_CREATED).update(
            state=OrderRefund.REFUND_STATE_FAILED
        )
        refund.refresh_from_db()
        if refund.state == OrderRefund.REFUND_STATE_CANCELED:
            return str(_('The refund was canceled before execution.')), ''
        logger.warning(
            'Bulk refund payment exception for order %s refund %s (%s): payment_exception',
            order.code,
            refund.local_id,
            refund.provider,
        )
        order.log_action(
            'eventyay.event.order.refund.failed',
            {'local_id': refund.local_id, 'provider': refund.provider, 'error_code': 'payment_exception'},
            user=user,
        )
        return (
            str(
                _('Refund failed via %(provider)s (%(error_code)s).')
                % {'provider': provider.verbose_name, 'error_code': 'payment_exception'}
            ),
            '',
        )

    refund.refresh_from_db()
    if refund.state in (OrderRefund.REFUND_STATE_FAILED, OrderRefund.REFUND_STATE_CANCELED):
        order.log_action(
            'eventyay.event.order.refund.failed',
            {'local_id': refund.local_id, 'provider': refund.provider},
            user=user,
        )
        return str(_('The payment provider declined the refund.')), ''
    if refund.state == OrderRefund.REFUND_STATE_DONE:
        return '', str(_('Refunded via %(provider)s.') % {'provider': provider.verbose_name})
    if refund.state == OrderRefund.REFUND_STATE_TRANSIT:
        return '', str(_('Refund in transit via %(provider)s.') % {'provider': provider.verbose_name})
    return '', str(_('Refund saved as pending via %(provider)s.') % {'provider': provider.verbose_name})


def execute_item_refunds(
    event: Event,
    batch: OrderRefundBatch,
    item: OrderRefundBatchItem,
    order: Order,
    refunds: Sequence[OrderRefund],
    unattempted: list[OrderRefund],
    user: User | None,
) -> OrderRefundBatchItem:
    # Phase 2: execute each refund outside the outer DB lock so provider calls never hold row locks.
    error_messages: list[str] = []
    status_notes: list[str] = []

    for refund in refunds:
        is_local = refund.provider in _LOCAL_REFUND_PROVIDERS
        if not is_local:
            # An external provider may already have paid out even if its call fails, so this refund must
            # never be canceled by the interruption cleanup.
            info = refund.info_data
            info.pop('bulk_refund_unattempted', None)
            refund.info_data = info
            changed = OrderRefund.objects.filter(pk=refund.pk, state=OrderRefund.REFUND_STATE_CREATED).update(
                info=refund.info
            )
            if not changed:
                continue
            unattempted.remove(refund)
        error_message, status_note = execute_refund(event, batch, order, refund, user)
        if is_local:
            unattempted.remove(refund)
        if error_message:
            error_messages.append(error_message)
        else:
            status_notes.append(status_note)

    return finalize_item(event, batch, item, user, error_messages=error_messages, status_notes=status_notes)


def refunds_cover_item(
    item: OrderRefundBatchItem, refunds: Sequence[OrderRefund], *, allow_pending_manual: bool,
) -> bool:
    return (
        len(refunds) == len(item_refund_ids(item))
        and bool(refunds)
        and all(
            refund.state in (OrderRefund.REFUND_STATE_DONE, OrderRefund.REFUND_STATE_TRANSIT)
            or (
                allow_pending_manual
                and refund.provider == 'manual'
                and refund.state == OrderRefund.REFUND_STATE_CREATED
            )
            for refund in refunds
        )
        and sum(refund.amount for refund in refunds) == item.requested_amount
    )


def finalize_item(
    event: Event,
    batch: OrderRefundBatch,
    item: OrderRefundBatchItem,
    user: User | None,
    *,
    error_messages: Sequence[str] = (),
    status_notes: Sequence[str] = (),
    recovering: bool = False,
) -> OrderRefundBatchItem:
    # Decide the outcome from refund states read under row locks, the same protocol as refund
    # completion and cancellation, so a refund changed meanwhile cannot let the order action run.
    order_action_error = ''
    with transaction.atomic():
        item = OrderRefundBatchItem.objects.select_for_update(of=OF_SELF).get(pk=item.pk, batch=batch)
        if item.status != OrderRefundBatchItem.STATUS_PROCESSING:
            return item
        locked_order = Order.objects.select_for_update(of=OF_SELF).get(pk=item.order_id, event=event)
        current_refunds = list(
            OrderRefund.objects.select_for_update(of=OF_SELF).filter(pk__in=item_refund_ids(item), order=locked_order)
            .order_by('pk')
        )
        successful_refunds = [
            refund
            for refund in current_refunds
            if refund.state not in (OrderRefund.REFUND_STATE_FAILED, OrderRefund.REFUND_STATE_CANCELED)
            and (
                refund.provider != 'giftcard'
                or (refund.state == OrderRefund.REFUND_STATE_DONE and refund.has_gift_card_credit())
            )
        ]
        any_success = bool(successful_refunds)
        any_failed = len(successful_refunds) != len(item_refund_ids(item)) or not any_success
        if recovering and not refunds_cover_item(
            item, successful_refunds, allow_pending_manual=batch.manual_state == 'created',
        ):
            return item
        if (
            any_success
            and not any_failed
            and batch.order_action != OrderRefundBatch.ACTION_DO_NOTHING
            and locked_order.status != Order.STATUS_CANCELED
        ):
            if batch.order_action == OrderRefundBatch.ACTION_MARK_REFUNDED:
                try:
                    mark_order_refunded(locked_order, user=user)
                except OrderError as exc:
                    order_action_error = str(exc)
            elif batch.order_action == OrderRefundBatch.ACTION_MARK_PENDING:
                if not (locked_order.status == Order.STATUS_PAID and locked_order.pending_sum <= Decimal('0.00')):
                    locked_order.status = Order.STATUS_PENDING
                    locked_order.set_expires(
                        now(),
                        locked_order.event.subevents.filter(
                            id__in=locked_order.positions.values_list('subevent_id', flat=True)
                        ),
                    )
                    locked_order.save(update_fields=['status', 'expires'])

        # Exclude CREATED refunds from refunded_amount so pending manual to-dos are reported separately.
        refunded_total = sum(
            (refund.amount for refund in successful_refunds if refund.state != OrderRefund.REFUND_STATE_CREATED),
            Decimal('0.00'),
        )

        if any_failed or order_action_error:
            final_status = OrderRefundBatchItem.STATUS_FAILED
            final_message = ' '.join([*error_messages, order_action_error]).strip()
            if not final_message:
                final_message = str(_('One or more refunds could not be completed.'))
        elif all(refund.state == OrderRefund.REFUND_STATE_DONE for refund in successful_refunds):
            final_status = OrderRefundBatchItem.STATUS_SUCCEEDED
            final_message = ' '.join(status_notes) or str(_('Refund completed.'))
        else:
            final_status = OrderRefundBatchItem.STATUS_PENDING
            final_message = ' '.join(status_notes) or str(_('Refunds are pending.'))

        item.status = final_status
        item.refunded_amount = refunded_total
        item.message = final_message
        item.processed_at = now()
        item.save(update_fields=['status', 'refunded_amount', 'message', 'processed_at'])

    if batch.internal_note and any_success:
        try:
            with transaction.atomic():
                locked_order.log_action('eventyay.event.order.refund.note', {'note': batch.internal_note}, user=user)
        except DatabaseError:
            logger.exception('Could not save the bulk refund note for order %s', locked_order.code)
            item.message = f'{item.message} {_("The internal note could not be saved.")}'.strip()
            item.save(update_fields=['message'])

    if batch.notify_attendee and any_success:
        try:
            locked_order.refresh_from_db(fields=['email', 'is_anonymized', 'locale'])
            send_attendee_refund_notification(locked_order, successful_refunds, user=user)
        except Order.DoesNotExist:
            return item
        except (SendMailException, DatabaseError, *_BROKER_PUBLISH_ERRORS):
            logger.exception('Could not queue the bulk refund notification for order %s', locked_order.code)
            item.message = f'{item.message} {_("The refund notification could not be queued.")}'.strip()
            item.save(update_fields=['message'])
    return item


def process_bulk_refund_item(
    event: Event,
    batch: OrderRefundBatch,
    item_pk: int,
    user: User | None,
) -> OrderRefundBatchItem:
    refunds: list[OrderRefund] = []
    order: Order | None = None

    # Phase 1: lock item and order, validate guards/settings, create OrderRefund records in CREATED state.
    with transaction.atomic():
        item = OrderRefundBatchItem.objects.select_for_update(of=OF_SELF).get(pk=item_pk, batch=batch)
        if item.status != OrderRefundBatchItem.STATUS_QUEUED:
            return item

        order = Order.objects.select_for_update(of=OF_SELF).get(pk=item.order_id, event=event)
        if item.order_revision and order_refund_revision(order) != item.order_revision:
            return mark_item_skipped(
                item,
                str(_('Refund history changed before batch execution; skipped to prevent duplicate refund.')),
            )

        available = order.payment_refund_sum
        if available <= Decimal('0.00'):
            return mark_item_skipped(item, str(_('No refundable balance remaining.')))

        target_amount = compute_order_refund_amount(
            order,
            batch.mode,
            event.currency,
            partial_amount=batch.partial_amount,
            percentage=batch.percentage,
            available_amount=available,
        )
        if item.requested_amount <= Decimal('0.00'):
            return mark_item_skipped(item, str(_('Computed refund amount is zero.')))
        target_amount = cap_to_currency(
            min(target_amount, item.requested_amount),
            min(available, item.requested_amount),
            event.currency,
        )
        if target_amount <= Decimal('0.00'):
            return mark_item_skipped(item, str(_('Computed refund amount is zero.')))

        comment = batch.comment or None

        if batch.refund_method == OrderRefundBatch.METHOD_GIFTCARD:
            if not event.allows_refund('giftcard'):
                return mark_item_skipped(
                    item,
                    str(_('Gift card refunds are disabled in the event cancellation settings.')),
                )
            refunds.append(
                OrderRefund(
                    order=order,
                    payment=None,
                    source=OrderRefund.REFUND_SOURCE_ADMIN,
                    state=OrderRefund.REFUND_STATE_CREATED,
                    execution_date=now(),
                    amount=target_amount,
                    provider='giftcard',
                    comment=comment,
                )
            )
        elif batch.refund_method == OrderRefundBatch.METHOD_MANUAL:
            if not event.allows_refund('manual'):
                return mark_item_skipped(
                    item,
                    str(_('Manual refunds are disabled in the event cancellation settings.')),
                )
            refunds.append(
                OrderRefund(
                    order=order,
                    payment=None,
                    source=OrderRefund.REFUND_SOURCE_ADMIN,
                    state=OrderRefund.REFUND_STATE_CREATED,
                    amount=target_amount,
                    provider='manual',
                    comment=comment,
                )
            )
        else:
            proposals, raw_remainder = build_auto_proposals(event, order, target_amount)
            auto_sum = sum(proposals.values(), Decimal('0.00'))

            if raw_remainder > Decimal('0.00'):
                remainder = cap_to_currency(raw_remainder, raw_remainder, event.currency)
                if batch.manual_fallback and event.allows_refund('manual') and remainder != raw_remainder:
                    return mark_item_skipped(
                        item,
                        str(
                            _(
                                'The remaining amount cannot be refunded in currency-valid units. '
                                'Refund this order individually.'
                            )
                        ),
                    )
                if batch.manual_fallback and event.allows_refund('manual'):
                    for payment, value in proposals.items():
                        refunds.append(
                            OrderRefund(
                                order=order,
                                payment=payment,
                                source=OrderRefund.REFUND_SOURCE_ADMIN,
                                state=OrderRefund.REFUND_STATE_CREATED,
                                amount=value,
                                provider=payment.provider,
                                comment=comment,
                            )
                        )
                    refunds.append(
                        OrderRefund(
                            order=order,
                            payment=None,
                            source=OrderRefund.REFUND_SOURCE_ADMIN,
                            state=OrderRefund.REFUND_STATE_CREATED,
                            amount=remainder,
                            provider='manual',
                            comment=comment,
                        )
                    )
                elif auto_sum <= Decimal('0.00'):
                    return mark_item_skipped(
                        item, str(_('No part of the requested amount can be refunded automatically.')),
                    )
                else:
                    return mark_item_skipped(
                        item,
                        str(
                            _(
                                'Only part of the requested amount can be refunded automatically. '
                                'Enable manual fallback or refund this order individually.'
                            )
                        ),
                    )
            else:
                for payment, value in proposals.items():
                    refunds.append(
                        OrderRefund(
                            order=order,
                            payment=payment,
                            source=OrderRefund.REFUND_SOURCE_ADMIN,
                            state=OrderRefund.REFUND_STATE_CREATED,
                            amount=value,
                            provider=payment.provider,
                            comment=comment,
                        )
                    )

        for refund in refunds:
            if refund.provider == 'giftcard':
                refund.info_data = {OrderRefund.GIFT_CARD_PROVIDER_MANAGED: True}
            elif refund.provider not in _LOCAL_REFUND_PROVIDERS:
                refund.info_data = {'bulk_refund_unattempted': True}
            refund.save()
            order.log_action(
                'eventyay.event.order.refund.created',
                {
                    'local_id': refund.local_id,
                    'provider': refund.provider,
                },
                user=user,
            )

        item.status = OrderRefundBatchItem.STATUS_PROCESSING
        item.requested_amount = target_amount
        item.refund_ids = [refund.pk for refund in refunds]
        item.save(update_fields=['status', 'requested_amount', 'refund_ids'])

    unattempted = list(refunds)
    completed = False
    try:
        item = execute_item_refunds(event, batch, item, order, refunds, unattempted, user)
        completed = True
    finally:
        if not completed:
            abort_interrupted_item(item, order, unattempted, user, preserve_settled=True)
    return item


def sync_batch_progress(batch: OrderRefundBatch) -> int:
    counts = batch.items.aggregate(
        total=Count('pk'),
        processed=Count('pk', filter=~Q(
            status__in=(OrderRefundBatchItem.STATUS_QUEUED, OrderRefundBatchItem.STATUS_PROCESSING),
        )),
    )
    processed = counts['processed']
    OrderRefundBatch.objects.filter(pk=batch.pk).update(processed_orders=processed)
    batch.processed_orders = processed
    return counts['total']


@contextmanager
def batch_worker_lock(batch_id: str) -> Iterator[bool]:
    # A session lock survives commits between phases and is released if the worker's connection dies.
    digest = hashlib.sha256(f'bulk-refund:{batch_id}'.encode()).digest()
    key = int.from_bytes(digest[:8], byteorder='big', signed=True)
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_try_advisory_lock(%s)', [key])
        acquired = cursor.fetchone()[0]
    try:
        yield acquired
    finally:
        if acquired:
            with connection.cursor() as cursor:
                cursor.execute('SELECT pg_advisory_unlock(%s)', [key])


def recover_interrupted_items(batch: OrderRefundBatch, user: User | None) -> None:
    for interrupted in batch.items.filter(status=OrderRefundBatchItem.STATUS_PROCESSING).select_related('order'):
        order = interrupted.order
        try:
            item = finalize_item(batch.event, batch, interrupted, user, recovering=True)
        except OrderRefundBatchItem.DoesNotExist:
            continue
        if item.status != OrderRefundBatchItem.STATUS_PROCESSING:
            continue
        reservations = order.refunds.filter(pk__in=item_refund_ids(item), state=OrderRefund.REFUND_STATE_CREATED)
        releasable = [
            refund for refund in reservations
            if refund.provider in _LOCAL_REFUND_PROVIDERS or refund.info_data.get('bulk_refund_unattempted') is True
        ]
        abort_interrupted_item(item, order, releasable, user)


@app.task(
    base=ProfiledEventTask,
    bind=True,
    acks_late=True,
    reject_on_worker_lost=True,
    max_retries=3,
    default_retry_delay=5,
    autoretry_for=(DatabaseError,),
)
def process_bulk_refund_batch(self, event: Event, batch_id: str) -> dict[str, int]:
    with scope(organizer=event.organizer, event=event), batch_worker_lock(str(UUID(batch_id))) as acquired:
        with transaction.atomic():
            batch = (
                OrderRefundBatch.objects.select_for_update(of=OF_SELF)
                .select_related('user')
                .get(pk=batch_id, event=event)
            )
            if not acquired and not self.request.called_directly and batch.status != OrderRefundBatch.STATUS_COMPLETED:
                raise self.retry()
            if not acquired or batch.status == OrderRefundBatch.STATUS_COMPLETED:
                return {'processed': batch.processed_orders, 'total': batch.total_orders}

            batch.status = OrderRefundBatch.STATUS_RUNNING
            batch.finished = None
            update_fields = ['status', 'finished']
            if batch.dispatched_at is None:
                batch.dispatched_at = now()
                update_fields.append('dispatched_at')
            batch.save(update_fields=update_fields)

        user = batch.user
        locale = (user.locale if user else None) or event.locale
        with language(locale, event.settings.region):
            finished = False
            try:
                recover_interrupted_items(batch, user)
                queued_item_pks = list(
                    batch.items.filter(status=OrderRefundBatchItem.STATUS_QUEUED).values_list('pk', flat=True)
                )
                sync_batch_progress(batch)
                safe_update_task_progress(self, batch.progress_percent)

                for item_pk in queued_item_pks:
                    try:
                        item = process_bulk_refund_item(event, batch, item_pk, user)
                        processed = item.status not in (
                            OrderRefundBatchItem.STATUS_QUEUED, OrderRefundBatchItem.STATUS_PROCESSING,
                        )
                    except OrderRefundBatchItem.DoesNotExist:
                        logger.warning('Bulk refund item %s in batch %s no longer exists; skipping.', item_pk, batch.pk)
                        processed = False
                    except (LockTimeoutException, OrderError) as exc:
                        logger.exception('Bulk refund failed for batch %s item %s', batch.pk, item_pk)
                        processed = bool(
                            OrderRefundBatchItem.objects.filter(pk=item_pk, batch=batch).exclude(
                                status=OrderRefundBatchItem.STATUS_PROCESSING,
                            ).update(
                                status=OrderRefundBatchItem.STATUS_FAILED,
                                message=str(exc),
                                processed_at=now(),
                            )
                        )
                    if processed:
                        OrderRefundBatch.objects.filter(pk=batch.pk).update(processed_orders=F('processed_orders') + 1)
                        batch.processed_orders += 1
                    else:
                        sync_batch_progress(batch)
                    safe_update_task_progress(self, batch.progress_percent)

                live_total = sync_batch_progress(batch)
                batch.status = (
                    OrderRefundBatch.STATUS_COMPLETED
                    if batch.processed_orders == live_total
                    else OrderRefundBatch.STATUS_FAILED
                )
                batch.finished = now()
                batch.save(update_fields=['status', 'finished'])
                safe_update_task_progress(self, batch.progress_percent)
                finished = True
            finally:
                if not finished:
                    logger.error('Bulk refund batch %s was interrupted.', batch.pk)
                    try:
                        OrderRefundBatch.objects.filter(pk=batch.pk).update(
                            status=OrderRefundBatch.STATUS_FAILED,
                            finished=now(),
                        )
                        sync_batch_progress(batch)
                    except DatabaseError:
                        logger.exception('Could not record interruption of bulk refund batch %s', batch.pk)
            return {'processed': batch.processed_orders, 'total': batch.total_orders}
