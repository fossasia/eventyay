from __future__ import annotations

import json
import logging
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django_scopes import scope

from eventyay.base.decimal import round_decimal
from eventyay.base.models import Order, OrderPayment, OrderPosition, OrderRefund, Quota
from eventyay.base.services.orders import OrderChangeManager, OrderError, _cancel_order

from .models import ResaleListing
from .settings import (
    FEE_MODE_FIXED,
    FEE_MODE_PERCENT,
    MAX_PRICE_ORIGINAL,
    MAX_PRICE_PERCENT,
    eligible_product_ids,
    marketplace_is_open,
    reservation_ttl,
)


logger = logging.getLogger(__name__)

# Stored on Order.meta_info so organizers can spot resale orders in control.
RESALE_ROLE_SELLER = 'seller'
RESALE_ROLE_BUYER = 'buyer'


class ResaleError(Exception):
    """Domain error for marketplace operations (safe to show to users)."""


def tag_order_resale(
    order: Order,
    *,
    role: str,
    listing: ResaleListing,
    related_order: Order | None = None,
) -> None:
    """Persist a durable resale role tag on the order (seller = resold, buyer = purchase)."""
    try:
        meta = json.loads(order.meta_info) if order.meta_info else {}
        if not isinstance(meta, dict):
            meta = {}
    except (TypeError, ValueError, json.JSONDecodeError):
        meta = {}
    meta['resale_role'] = role
    meta['resale_listing_id'] = listing.pk
    if related_order is not None:
        meta['resale_related_order'] = related_order.code
    order.meta_info = json.dumps(meta)
    order.save(update_fields=['meta_info'])
    # Drop cached property so later reads in the same request see the new tag.
    order.__dict__.pop('meta_info_data', None)


def order_resale_meta(order: Order) -> dict:
    """Return resale meta keys for an order, or empty dict."""
    meta = order.meta_info_data or {}
    if not isinstance(meta, dict):
        return {}
    if meta.get('resale_role') in (RESALE_ROLE_SELLER, RESALE_ROLE_BUYER):
        return meta
    return {}


def quantize_money(value: Decimal, currency: str) -> Decimal:
    return round_decimal(value, currency)


def calculate_fee(event, price: Decimal) -> Decimal:
    mode = event.settings.get('resale_fee_mode', as_type=str) or FEE_MODE_FIXED
    price = quantize_money(price, event.currency)
    if mode == FEE_MODE_PERCENT:
        percent = Decimal(event.settings.get('resale_fee_percent', as_type=Decimal) or 0)
        fee = quantize_money(price * percent / Decimal('100'), event.currency)
    else:
        fee = quantize_money(Decimal(event.settings.get('resale_fee_fixed', as_type=Decimal) or 0), event.currency)
    return min(fee, price)


def calculate_seller_payout(event, price: Decimal) -> tuple[Decimal, Decimal]:
    fee = calculate_fee(event, price)
    return fee, quantize_money(price - fee, event.currency)


def max_allowed_price(position: OrderPosition) -> Decimal:
    event = position.order.event
    mode = event.settings.get('resale_max_price_mode', as_type=str)
    if mode == MAX_PRICE_ORIGINAL:
        percent = Decimal('100')
    elif mode == MAX_PRICE_PERCENT:
        try:
            percent = Decimal(event.settings.get('resale_max_price_percent', as_type=str))
        except (TypeError, ValueError, InvalidOperation):
            return Decimal('0')
        if not percent.is_finite() or not Decimal('0') < percent <= Decimal('100'):
            return Decimal('0')
    else:
        # Do not allow listing above a missing or unrecognized configured cap.
        return Decimal('0')
    places = settings.CURRENCY_PLACES.get(event.currency, 2)
    return (position.price * percent / Decimal('100')).quantize(Decimal('1').scaleb(-places), ROUND_DOWN)


def position_has_checkin(position: OrderPosition) -> bool:
    return position.checkins.exists()


def is_position_eligible(
    event,
    position: OrderPosition,
    *,
    ignore_listing: ResaleListing | None = None,
    require_open: bool = True,
) -> tuple[bool, str]:
    """Return (ok, reason) for whether a position may be listed or traded."""
    if position.order.event_id != event.pk:
        return False, _('This ticket does not belong to this event.')
    with scope(organizer=event.organizer, event=event):
        return _is_position_eligible(event, position, ignore_listing=ignore_listing, require_open=require_open)


def _is_position_eligible(event, position, *, ignore_listing, require_open):
    if require_open and not marketplace_is_open(event):
        return False, _('The ticket marketplace is not open.')
    if position.canceled:
        return False, _('This ticket has been cancelled.')
    if position.addon_to_id:
        return False, _('Add-on products cannot be resold separately.')
    if position.addons.filter(canceled=False).exists():
        return False, _('Tickets with active add-ons cannot be resold yet.')
    if position.seat_id:
        return False, _('Seated tickets cannot be resold yet.')
    if not position.product.admission:
        return False, _('Only admission tickets can be listed for resale.')
    if position.order.status not in (Order.STATUS_PAID, Order.STATUS_PENDING):
        return False, _('Only paid or pending orders can be resold.')
    if position.order.status == Order.STATUS_PENDING and position.order.pending_sum > 0:
        return False, _('This order is not fully paid.')
    if position.order.status != Order.STATUS_PAID:
        return False, _('Only paid tickets can be listed for resale.')
    refund_sum = position.order.refunds.filter(
        state__in=(
            OrderRefund.REFUND_STATE_EXTERNAL,
            OrderRefund.REFUND_STATE_DONE,
            OrderRefund.REFUND_STATE_TRANSIT,
            OrderRefund.REFUND_STATE_CREATED,
        )
    ).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    if refund_sum >= position.price:
        return False, _('Refunded tickets cannot be resold.')
    product_ids = eligible_product_ids(event)
    if product_ids and position.product_id not in product_ids:
        return False, _('This ticket type is not eligible for resale.')
    if position_has_checkin(position):
        return False, _('Checked-in tickets cannot be resold.')
    listing = getattr(position, 'resale_listing', None)
    if listing is not None and (ignore_listing is None or listing.pk != ignore_listing.pk):
        if listing.status in (
            ResaleListing.STATUS_AVAILABLE,
            ResaleListing.STATUS_RESERVED,
            ResaleListing.STATUS_SOLD,
        ):
            return False, _('This ticket is already listed or sold.')
    return True, ''


@transaction.atomic
def create_listing(*, event, position: OrderPosition, price: Decimal) -> ResaleListing:
    with scope(organizer=event.organizer, event=event):
        position = (
            OrderPosition.objects.select_for_update()
            .select_related('order', 'product')
            .get(pk=position.pk, order__event=event)
        )
        ok, reason = is_position_eligible(event, position)
        if not ok:
            raise ResaleError(reason)

        max_price = max_allowed_price(position)
        try:
            price = Decimal(price)
        except (TypeError, ValueError, InvalidOperation) as exc:
            raise ResaleError(_('Enter a valid resale price.')) from exc
        if not price.is_finite() or price <= Decimal('0.00'):
            raise ResaleError(_('The resale price must be greater than zero.'))
        if price > max_price:
            raise ResaleError(
                _('The resale price cannot exceed the maximum resale price of {price}.').format(price=max_price)
            )

        price = quantize_money(price, event.currency)
        if price <= Decimal('0.00'):
            raise ResaleError(_('The resale price must be greater than zero.'))
        fee, payout = calculate_seller_payout(event, price)
        existing = getattr(position, 'resale_listing', None)
        if existing is not None and existing.status == ResaleListing.STATUS_WITHDRAWN:
            listing = ResaleListing.objects.select_for_update().get(pk=existing.pk, event=event)
            listing.seller_order = position.order
            listing.price = price
            listing.original_price = position.price
            listing.fee_amount = fee
            listing.seller_payout = payout
            listing.status = ResaleListing.STATUS_AVAILABLE
            listing.withdrawn_at = None
            listing.reserved_until = None
            listing.reserved_session = ''
            listing.reservation_token = ''
            listing.buyer_order = None
            listing.buyer_position = None
            listing.refund = None
            listing.refund_status = ResaleListing.REFUND_NONE
            listing.sold_at = None
            listing.save()
        else:
            listing = ResaleListing.objects.create(
                event=event,
                position=position,
                seller_order=position.order,
                price=price,
                original_price=position.price,
                fee_amount=fee,
                seller_payout=payout,
                status=ResaleListing.STATUS_AVAILABLE,
            )
        position.order.log_action(
            'eventyay.plugins.resale.listing.created',
            data={
                'listing': listing.pk,
                'position': position.pk,
                'price': str(price),
                'fee': str(fee),
                'payout': str(payout),
            },
        )
        return listing


@transaction.atomic
def withdraw_listing(*, listing: ResaleListing) -> ResaleListing:
    event = listing.event
    with scope(organizer=event.organizer, event=event):
        listing = (
            ResaleListing.objects.select_for_update().select_related('seller_order').get(pk=listing.pk, event=event)
        )
        if listing.status == ResaleListing.STATUS_RESERVED:
            raise ResaleError(_('This listing is currently reserved and cannot be withdrawn.'))
        if listing.status == ResaleListing.STATUS_SOLD:
            raise ResaleError(_('This listing has already been sold.'))
        if listing.status == ResaleListing.STATUS_WITHDRAWN:
            return listing
        listing.status = ResaleListing.STATUS_WITHDRAWN
        listing.withdrawn_at = now()
        listing.reserved_until = None
        listing.reserved_session = ''
        listing.reservation_token = ''
        listing.save(
            update_fields=[
                'status',
                'withdrawn_at',
                'reserved_until',
                'reserved_session',
                'reservation_token',
                'updated',
            ]
        )
        listing.seller_order.log_action(
            'eventyay.plugins.resale.listing.withdrawn',
            data={'listing': listing.pk, 'position': listing.position_id},
        )
        return listing


def _seller_ticket_is_canceled(listing: ResaleListing) -> bool:
    # Read durable state after taking the listing lock, not a potentially stale
    # related object from the signal or the caller.
    return (
        OrderPosition.all.filter(
            pk=listing.position_id,
            order_id=listing.seller_order_id,
            order__event_id=listing.event_id,
        )
        .filter(Q(canceled=True) | Q(order__status=Order.STATUS_CANCELED))
        .exists()
    )


@transaction.atomic
def withdraw_canceled_seller_listings(event, order_id: int) -> None:
    """Withdraw unsold, unreserved listings after a seller cancellation commits."""
    with scope(organizer=event.organizer, event=event):
        listings = (
            ResaleListing.objects.select_for_update()
            .filter(event=event, seller_order_id=order_id, status=ResaleListing.STATUS_AVAILABLE)
            .order_by('pk')
        )
        for listing in listings:
            if _seller_ticket_is_canceled(listing):
                withdraw_listing(listing=listing)


@transaction.atomic
def release_reservation(*, listing: ResaleListing, session_key: str | None = None) -> ResaleListing:
    """Return a reserved listing to the available pool (e.g. after a failed cart add).

    When ``session_key`` is provided, clear only the exact reservation generation
    represented by the supplied listing snapshot.
    """
    event = listing.event
    with scope(organizer=event.organizer, event=event):
        expected_token = listing.reservation_token
        listing = ResaleListing.objects.select_for_update().get(pk=listing.pk, event=event)
        if listing.status != ResaleListing.STATUS_RESERVED:
            return listing
        if session_key is not None and (
            listing.reserved_session != session_key or listing.reservation_token != expected_token
        ):
            return listing
        listing.status = ResaleListing.STATUS_AVAILABLE
        listing.reserved_until = None
        listing.reserved_session = ''
        listing.reservation_token = ''
        listing.buyer_order = None
        listing.save(
            update_fields=[
                'status',
                'reserved_until',
                'reserved_session',
                'reservation_token',
                'buyer_order',
                'updated',
            ]
        )
        return listing


@transaction.atomic
def release_expired_reservations(event) -> int:
    with scope(organizer=event.organizer, event=event):
        qs = ResaleListing.objects.select_for_update().filter(
            event=event,
            status=ResaleListing.STATUS_RESERVED,
            reserved_until__lte=now(),
        )
        released = 0
        for listing in qs:
            listing.seller_order.log_action(
                'eventyay.plugins.resale.reservation.expired',
                data={'listing': listing.pk, 'expired_at': listing.reserved_until.isoformat()},
            )
            listing.status = ResaleListing.STATUS_AVAILABLE
            listing.reserved_until = None
            listing.reserved_session = ''
            listing.reservation_token = ''
            listing.buyer_order = None
            listing.save(
                update_fields=[
                    'status',
                    'reserved_until',
                    'reserved_session',
                    'reservation_token',
                    'buyer_order',
                    'updated',
                ]
            )
            released += 1
        return released


@transaction.atomic
def reserve_listing(*, listing: ResaleListing, session_key: str) -> ResaleListing:
    event = listing.event
    with scope(organizer=event.organizer, event=event):
        return _reserve_listing(event=event, listing=listing, session_key=session_key)


def _reserve_listing(*, event, listing, session_key):
    release_expired_reservations(listing.event)
    listing = (
        ResaleListing.objects.select_for_update()
        .select_related('position', 'position__product', 'position__order', 'event')
        .get(pk=listing.pk, event=event)
    )
    if not marketplace_is_open(listing.event):
        raise ResaleError(_('The ticket marketplace is not open.'))
    if not session_key:
        raise ResaleError(_('A valid buyer session is required.'))
    if listing.position.order_id != listing.seller_order_id:
        raise ResaleError(_('This ticket no longer belongs to the original seller order.'))
    if listing.status == ResaleListing.STATUS_RESERVED and listing.reserved_session == session_key:
        ok, reason = is_position_eligible(listing.event, listing.position, ignore_listing=listing)
        if not ok:
            raise ResaleError(reason)
        listing.reserved_until = now() + reservation_ttl(listing.event)
        if not listing.reservation_token:
            listing.reservation_token = uuid4().hex
        listing.save(update_fields=['reserved_until', 'reservation_token', 'updated'])
        return listing
    if listing.status != ResaleListing.STATUS_AVAILABLE:
        raise ResaleError(_('This ticket is no longer available.'))
    ok, reason = is_position_eligible(listing.event, listing.position, ignore_listing=listing)
    if not ok:
        raise ResaleError(reason)
    listing.status = ResaleListing.STATUS_RESERVED
    listing.reserved_session = session_key
    listing.reservation_token = uuid4().hex
    listing.reserved_until = now() + reservation_ttl(listing.event)
    listing.save(update_fields=['status', 'reserved_session', 'reservation_token', 'reserved_until', 'updated'])
    listing.seller_order.log_action(
        'eventyay.plugins.resale.listing.reserved',
        data={'listing': listing.pk, 'until': listing.reserved_until.isoformat()},
    )
    return listing


def reservation_tag(listing: ResaleListing) -> str:
    return f'resale:{listing.pk}:{listing.reservation_token}'


def _buyer_owns_listing(listing: ResaleListing, buyer_order: Order, buyer_position: OrderPosition) -> bool:
    # A previous reservation's voucher must never authorize the current hold.
    return (
        bool(listing.reservation_token)
        and buyer_position.order_id == buyer_order.pk
        and not buyer_position.canceled
        and buyer_position.voucher_id is not None
        and buyer_position.voucher.tag == reservation_tag(listing)
    )


@transaction.atomic
def complete_resale(*, listing: ResaleListing, buyer_order: Order, buyer_position: OrderPosition) -> ResaleListing:
    """Invalidate the seller ticket and refund the seller after buyer payment."""
    event = listing.event
    if buyer_order.event_id != event.pk:
        raise ResaleError(_('This purchase does not belong to this event.'))
    with scope(organizer=event.organizer, event=event):
        return _complete_resale(event=event, listing=listing, buyer_order=buyer_order, buyer_position=buyer_position)


def _complete_resale(*, event, listing, buyer_order, buyer_position):
    listing = (
        ResaleListing.objects.select_for_update()
        .select_related('position', 'position__product', 'position__order', 'seller_order', 'event')
        .get(pk=listing.pk, event=event)
    )
    if listing.status == ResaleListing.STATUS_SOLD:
        if listing.buyer_order_id == buyer_order.pk and listing.buyer_position_id == buyer_position.pk:
            # Idempotent retry: ensure both orders still carry the resale tag.
            tag_order_resale(
                listing.seller_order,
                role=RESALE_ROLE_SELLER,
                listing=listing,
                related_order=buyer_order,
            )
            tag_order_resale(
                buyer_order,
                role=RESALE_ROLE_BUYER,
                listing=listing,
                related_order=listing.seller_order,
            )
            return listing
        raise ResaleError(_('This listing has already been sold to another buyer.'))

    # Only the order that holds the active reservation may complete the sale.
    # Available/expired listings must not be claimed by a late payment.
    buyer_position = (
        OrderPosition.all.select_for_update(of=('self',))
        .select_related('voucher')
        .filter(pk=buyer_position.pk, order=buyer_order)
        .first()
    )
    if buyer_position is None:
        raise ResaleError(_('This purchase has no matching ticket.'))
    if listing.status != ResaleListing.STATUS_RESERVED or not listing.reserved_until or listing.reserved_until <= now():
        raise ResaleError(_('This reservation is no longer valid for this purchase.'))
    if (
        buyer_order.event_id != listing.event_id
        or buyer_order.status != Order.STATUS_PAID
        or buyer_order.pk == listing.seller_order_id
    ):
        raise ResaleError(_('This purchase is not eligible to complete the resale.'))
    if not _buyer_owns_listing(listing, buyer_order, buyer_position):
        raise ResaleError(_('This order does not hold the reservation for this listing.'))

    seller_position = listing.position
    if (
        seller_position.order_id != listing.seller_order_id
        or seller_position.product_id != buyer_position.product_id
        or seller_position.variation_id != buyer_position.variation_id
        or seller_position.subevent_id != buyer_position.subevent_id
        or listing.price != buyer_position.price
        or seller_position.price != listing.original_price
    ):
        raise ResaleError(_('The original or replacement ticket no longer matches this listing.'))
    ok, reason = is_position_eligible(
        listing.event,
        seller_position,
        ignore_listing=listing,
        require_open=False,
    )
    if not ok:
        raise ResaleError(reason)
    if seller_position.canceled:
        raise ResaleError(_('The original ticket is already cancelled.'))

    # The seller agreed to the fee and payout saved at listing creation.
    fee, payout = listing.fee_amount, listing.seller_payout

    # Invalidate the seller ticket. OrderChangeManager refuses to empty an order,
    # so single-ticket seller orders are cancelled wholesale. Retain
    # payment_credit - payout on the order (processing fee + any discount vs
    # original paid amount) so a later payout refund does not leave an unexplained
    # overpayment. listing.fee_amount stays the marketplace processing fee only.
    remaining = listing.seller_order.positions.filter(canceled=False).exclude(pk=seller_position.pk).count()
    try:
        if remaining == 0:
            paid_credit = listing.seller_order.payment_refund_sum
            retained = quantize_money(max(paid_credit - payout, Decimal('0.00')), listing.event.currency)
            cancel_kwargs = {'send_mail': True, 'cancel_invoice': True}
            if retained > Decimal('0.00'):
                cancel_kwargs['cancellation_fee'] = retained
            _cancel_order(listing.seller_order, **cancel_kwargs)
            listing.seller_order.refresh_from_db()
        else:
            ocm = OrderChangeManager(listing.seller_order, notify=False)
            ocm.cancel(seller_position)
            ocm.commit(check_quotas=False)
    except (OrderError, Quota.QuotaExceededException) as exc:
        raise ResaleError(str(exc)) from exc

    listing.fee_amount = fee
    listing.seller_payout = payout
    listing.status = ResaleListing.STATUS_SOLD
    listing.sold_at = now()
    listing.buyer_order = buyer_order
    listing.buyer_position = buyer_position
    listing.reserved_until = None
    listing.reserved_session = ''
    listing.reservation_token = ''
    listing.refund_status = ResaleListing.REFUND_PENDING
    listing.save()

    tag_order_resale(
        listing.seller_order,
        role=RESALE_ROLE_SELLER,
        listing=listing,
        related_order=buyer_order,
    )
    tag_order_resale(
        buyer_order,
        role=RESALE_ROLE_BUYER,
        listing=listing,
        related_order=listing.seller_order,
    )

    listing.seller_order.log_action(
        'eventyay.plugins.resale.listing.sold',
        data={
            'listing': listing.pk,
            'buyer_order': buyer_order.code,
            'fee': str(fee),
            'payout': str(payout),
        },
    )
    buyer_order.log_action(
        'eventyay.plugins.resale.purchase.completed',
        data={'listing': listing.pk, 'seller_order': listing.seller_order.code},
    )

    try:
        _refund_seller(listing)
    except Exception:
        logger.exception('Resale refund failed for listing %s', listing.pk)
        listing.refund_status = ResaleListing.REFUND_FAILED
        listing.save(update_fields=['refund_status', 'updated'])
        listing.seller_order.log_action(
            'eventyay.plugins.resale.refund.failed',
            data={'listing': listing.pk, 'payout': str(payout)},
        )
    return listing


def _refund_seller(listing: ResaleListing) -> None:
    order = listing.seller_order
    amount = listing.seller_payout
    if amount <= Decimal('0.00'):
        listing.refund_status = ResaleListing.REFUND_DONE
        listing.save(update_fields=['refund_status', 'updated'])
        return

    # Prefer a confirmed payment that still has enough refundable balance.
    payment = None
    for candidate in order.payments.filter(state=OrderPayment.PAYMENT_STATE_CONFIRMED).order_by('-payment_date', '-pk'):
        existing_refunds = candidate.refunds.filter(
            state__in=(
                OrderRefund.REFUND_STATE_EXTERNAL,
                OrderRefund.REFUND_STATE_DONE,
                OrderRefund.REFUND_STATE_TRANSIT,
                OrderRefund.REFUND_STATE_CREATED,
            )
        ).aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
        available = candidate.amount - existing_refunds
        if available >= amount:
            payment = candidate
            break
    # Never submit a provider refund above its refundable payment balance.
    # If several payments would be needed, leave one manual refund intent for review.

    refund = order.refunds.create(
        payment=payment,
        source=OrderRefund.REFUND_SOURCE_ADMIN,
        state=OrderRefund.REFUND_STATE_CREATED,
        amount=amount,
        comment=_('Ticket resale payout (fee {fee} retained)').format(fee=listing.fee_amount),
        provider=payment.provider if payment else 'manual',
    )
    listing.refund = refund
    listing.save(update_fields=['refund', 'updated'])

    if payment is not None:
        try:
            payment.payment_provider.execute_refund(refund)
        except Exception:
            refund.state = OrderRefund.REFUND_STATE_FAILED
            refund.save(update_fields=['state'])
            raise
        refund.refresh_from_db()
        if refund.state == OrderRefund.REFUND_STATE_DONE:
            listing.refund_status = ResaleListing.REFUND_DONE
        elif refund.state in (OrderRefund.REFUND_STATE_FAILED, OrderRefund.REFUND_STATE_CANCELED):
            listing.refund_status = ResaleListing.REFUND_FAILED
        else:
            listing.refund_status = ResaleListing.REFUND_PENDING
    else:
        refund.state = OrderRefund.REFUND_STATE_CREATED
        refund.save(update_fields=['state'])
        listing.refund_status = ResaleListing.REFUND_PENDING

    listing.save(update_fields=['refund_status', 'updated'])
    listing.seller_order.log_action(
        'eventyay.plugins.resale.refund.created',
        data={'listing': listing.pk, 'refund': refund.pk, 'amount': str(amount)},
    )


def eligible_available_listings_qs(event):
    """Stored available listings whose original paid ticket remains eligible for display."""
    return ResaleListing.objects.filter(
        event=event,
        status=ResaleListing.STATUS_AVAILABLE,
        position__canceled=False,
        seller_order__status=Order.STATUS_PAID,
        seller_order_id=F('position__order_id'),
        seller_order__event=event,
    ).exclude(position__checkins__isnull=False)


def available_listings_qs(event):
    release_expired_reservations(event)
    return (
        eligible_available_listings_qs(event)
        .select_related('position', 'position__product', 'position__variation')
        .order_by('price', 'created')
    )


def seller_listings_for_order(order: Order):
    """All listings for a seller order, including withdrawn (for status monitoring)."""
    return (
        ResaleListing.objects.filter(event=order.event, seller_order=order)
        .select_related('position', 'position__product', 'position__variation')
        .order_by('-updated', '-pk')
    )
