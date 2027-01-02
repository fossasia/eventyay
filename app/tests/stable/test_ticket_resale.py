"""Ticket resale marketplace (#7669) — core eligibility, fees, list/withdraw/reserve."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils.timezone import now
from django_scopes import ScopeError, get_scope, scope

from eventyay.base.models import (
    Event,
    Order,
    OrderPayment,
    OrderPosition,
    OrderRefund,
    Organizer,
    Product,
    Quota,
    Voucher,
)
from eventyay.base.payment import ManualPayment
from eventyay.plugins.resale.forms import ResaleSellForm
from eventyay.plugins.resale.models import ResaleListing
from eventyay.plugins.resale.services import (
    RESALE_ROLE_BUYER,
    RESALE_ROLE_SELLER,
    ResaleError,
    available_listings_qs,
    calculate_fee,
    calculate_seller_payout,
    complete_resale,
    create_listing,
    is_position_eligible,
    marketplace_is_open,
    release_expired_reservations,
    release_reservation,
    reservation_tag,
    reserve_listing,
    tag_order_resale,
    withdraw_listing,
)


@pytest.fixture(autouse=True)
def mocked_payment_provider(monkeypatch):
    def execute_refund(_self, refund):
        refund.state = OrderRefund.REFUND_STATE_DONE
        refund.save(update_fields=['state'])

    monkeypatch.setattr(ManualPayment, 'execute_refund', execute_refund)


@pytest.fixture
def resale_event(event):
    with scope(organizer=event.organizer, event=event):
        event.plugins = (event.plugins + ',eventyay.plugins.resale').strip(',')
        event.save(update_fields=['plugins'])
        event.settings.set('resale_enabled', True)
        event.settings.set('resale_fee_mode', 'fixed')
        event.settings.set('resale_fee_fixed', Decimal('5.00'))
        event.settings.set('resale_reservation_minutes', 30)
    return event


@pytest.fixture
def ticket_product(resale_event):
    with scope(organizer=resale_event.organizer, event=resale_event):
        product = Product.objects.create(
            event=resale_event,
            name='Congress Ticket',
            default_price=Decimal('200.00'),
            admission=True,
        )
        quota = Quota.objects.create(event=resale_event, name='Tickets', size=10)
        quota.products.add(product)
        return product


@pytest.fixture
def paid_position(resale_event, ticket_product):
    with scope(organizer=resale_event.organizer, event=resale_event):
        order = Order.objects.create(
            event=resale_event,
            status=Order.STATUS_PAID,
            expires=now() + timedelta(days=1),
            total=Decimal('200.00'),
            code='SELLER1',
            email='seller@example.com',
            datetime=now(),
            locale='en',
        )
        return OrderPosition.objects.create(
            order=order,
            product=ticket_product,
            price=Decimal('200.00'),
            attendee_name_parts={'_legacy': 'Seller Person'},
            attendee_email='seller@example.com',
        )


@pytest.mark.django_db
def test_marketplace_disabled_by_default(event):
    with scope(organizer=event.organizer, event=event):
        event.plugins = (event.plugins + ',eventyay.plugins.resale').strip(',')
        event.save(update_fields=['plugins'])
        assert marketplace_is_open(event) is False


@pytest.mark.django_db
def test_marketplace_open_when_enabled(resale_event):
    with scope(organizer=resale_event.organizer, event=resale_event):
        assert marketplace_is_open(resale_event) is True
        resale_event.settings.set('resale_suspended', True)
        assert marketplace_is_open(resale_event) is False


@pytest.mark.django_db
def test_fee_calculation_fixed_and_percent(resale_event):
    with scope(organizer=resale_event.organizer, event=resale_event):
        assert calculate_fee(resale_event, Decimal('200.00')) == Decimal('5.00')
        fee, payout = calculate_seller_payout(resale_event, Decimal('200.00'))
        assert fee == Decimal('5.00')
        assert payout == Decimal('195.00')

        resale_event.settings.set('resale_fee_mode', 'percent')
        resale_event.settings.set('resale_fee_percent', Decimal('10.00'))
        assert calculate_fee(resale_event, Decimal('200.00')) == Decimal('20.00')


@pytest.mark.django_db
def test_resale_uses_event_currency_precision(resale_event):
    with scope(organizer=resale_event.organizer, event=resale_event):
        resale_event.currency = 'JPY'
        resale_event.save(update_fields=['currency'])
        resale_event.settings.set('resale_fee_fixed', Decimal('1.50'))

        assert calculate_fee(resale_event, Decimal('200.00')) == Decimal('2')
        form = ResaleSellForm(data={'price': '1', 'confirm': 'on'}, currency='JPY')
        assert form.is_valid()


@pytest.mark.django_db
def test_create_listing_and_reject_overprice(resale_event, paid_position, ticket_product):
    with scope(organizer=resale_event.organizer, event=resale_event):
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('180.00'))
        assert listing.status == ResaleListing.STATUS_AVAILABLE
        assert listing.fee_amount == Decimal('5.00')
        assert listing.seller_payout == Decimal('175.00')

        other_order = Order.objects.create(
            event=resale_event,
            status=Order.STATUS_PAID,
            expires=now() + timedelta(days=1),
            total=Decimal('200.00'),
            code='SELLER2',
            email='seller2@example.com',
            datetime=now(),
            locale='en',
        )
        other_pos = OrderPosition.objects.create(
            order=other_order,
            product=ticket_product,
            price=Decimal('200.00'),
        )
        with pytest.raises(ResaleError):
            create_listing(event=resale_event, position=other_pos, price=Decimal('250.00'))


@pytest.mark.django_db
def test_duplicate_listing_blocked(resale_event, paid_position):
    with scope(organizer=resale_event.organizer, event=resale_event):
        create_listing(event=resale_event, position=paid_position, price=Decimal('200.00'))
        ok, _reason = is_position_eligible(resale_event, paid_position)
        assert ok is False
        with pytest.raises(ResaleError):
            create_listing(event=resale_event, position=paid_position, price=Decimal('200.00'))


@pytest.mark.django_db
def test_withdraw_and_reserve_flow(resale_event, paid_position):
    with scope(organizer=resale_event.organizer, event=resale_event):
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('200.00'))
        reserved = reserve_listing(listing=listing, session_key='buyer-session')
        assert reserved.status == ResaleListing.STATUS_RESERVED
        with pytest.raises(ResaleError):
            withdraw_listing(listing=reserved)

        reserved.reserved_until = now() - timedelta(minutes=1)
        reserved.save(update_fields=['reserved_until'])
        assert release_expired_reservations(resale_event) == 1
        reserved.refresh_from_db()
        assert reserved.status == ResaleListing.STATUS_AVAILABLE

        withdraw_listing(listing=reserved)
        reserved.refresh_from_db()
        assert reserved.status == ResaleListing.STATUS_WITHDRAWN


@pytest.mark.django_db
def test_checked_in_ticket_not_eligible(resale_event, paid_position):
    from eventyay.base.models import Checkin, CheckinList

    with scope(organizer=resale_event.organizer, event=resale_event):
        cl = CheckinList.objects.create(event=resale_event, name='Gate', all_products=True)
        Checkin.objects.create(position=paid_position, list=cl)
        ok, reason = is_position_eligible(resale_event, paid_position)
        assert ok is False
        assert 'Checked-in' in str(reason)


@pytest.mark.django_db
def test_product_filter_restricts_eligibility(resale_event, paid_position, ticket_product):
    with scope(organizer=resale_event.organizer, event=resale_event):
        other = Product.objects.create(
            event=resale_event,
            name='Other',
            default_price=Decimal('10.00'),
            admission=True,
        )
        resale_event.settings.set('resale_products', [str(other.pk)])
        ok, _reason = is_position_eligible(resale_event, paid_position)
        assert ok is False

        resale_event.settings.set('resale_products', [str(ticket_product.pk)])
        ok, _reason = is_position_eligible(resale_event, paid_position)
        assert ok is True


@pytest.mark.django_db
def test_non_admission_product_not_eligible(resale_event, paid_position):
    with scope(organizer=resale_event.organizer, event=resale_event):
        paid_position.product.admission = False
        paid_position.product.save(update_fields=['admission'])
        ok, reason = is_position_eligible(resale_event, paid_position)
        assert ok is False
        assert 'admission' in str(reason).lower()


@pytest.mark.django_db
def test_withdrawn_listing_can_be_relisted(resale_event, paid_position):
    with scope(organizer=resale_event.organizer, event=resale_event):
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('200.00'))
        withdraw_listing(listing=listing)
        relisted = create_listing(event=resale_event, position=paid_position, price=Decimal('180.00'))
        assert relisted.pk == listing.pk
        assert relisted.status == ResaleListing.STATUS_AVAILABLE
        assert relisted.price == Decimal('180.00')
        assert ResaleListing.objects.filter(position=paid_position).count() == 1


@pytest.mark.django_db
def test_complete_resale_rejects_expired_reservation(resale_event, paid_position, ticket_product):
    with scope(organizer=resale_event.organizer, event=resale_event):
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('200.00'))
        reserve_listing(listing=listing, session_key='buyer-a')
        listing.reserved_until = now() - timedelta(minutes=1)
        listing.save(update_fields=['reserved_until'])
        release_expired_reservations(resale_event)
        listing.refresh_from_db()
        assert listing.status == ResaleListing.STATUS_AVAILABLE

        buyer_order = Order.objects.create(
            event=resale_event,
            status=Order.STATUS_PAID,
            expires=now() + timedelta(days=1),
            total=Decimal('200.00'),
            code='BUYER1',
            email='buyer@example.com',
            datetime=now(),
            locale='en',
        )
        buyer_pos = OrderPosition.objects.create(
            order=buyer_order,
            product=ticket_product,
            price=Decimal('200.00'),
        )
        with pytest.raises(ResaleError):
            complete_resale(listing=listing, buyer_order=buyer_order, buyer_position=buyer_pos)


@pytest.mark.django_db
def test_release_reservation_only_clears_own_session(resale_event, paid_position):
    from eventyay.plugins.resale.services import release_reservation

    with scope(organizer=resale_event.organizer, event=resale_event):
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('200.00'))
        reserve_listing(listing=listing, session_key='buyer-a')
        listing.refresh_from_db()
        assert listing.status == ResaleListing.STATUS_RESERVED

        # A different session must not clear buyer-a's hold.
        release_reservation(listing=listing, session_key='buyer-b')
        listing.refresh_from_db()
        assert listing.status == ResaleListing.STATUS_RESERVED
        assert listing.reserved_session == 'buyer-a'

        release_reservation(listing=listing, session_key='buyer-a')
        listing.refresh_from_db()
        assert listing.status == ResaleListing.STATUS_AVAILABLE
        assert listing.reserved_session == ''


@pytest.mark.django_db
def test_refunded_ticket_not_eligible(resale_event, paid_position):
    from eventyay.base.models import OrderRefund

    with scope(organizer=resale_event.organizer, event=resale_event):
        paid_position.order.refunds.create(
            state=OrderRefund.REFUND_STATE_DONE,
            source=OrderRefund.REFUND_SOURCE_ADMIN,
            amount=Decimal('200.00'),
            provider='manual',
        )
        ok, reason = is_position_eligible(resale_event, paid_position)
        assert ok is False
        assert 'Refunded' in str(reason)


@pytest.mark.django_db
def test_complete_resale_tags_seller_and_buyer_orders(resale_event, paid_position, ticket_product):
    with scope(organizer=resale_event.organizer, event=resale_event):
        seller_order = paid_position.order
        OrderPayment.objects.create(
            order=seller_order,
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=Decimal('200.00'),
            provider='manual',
            payment_date=now(),
        )
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('200.00'))
        reserve_listing(listing=listing, session_key='buyer-a')
        listing.refresh_from_db()

        voucher = Voucher.objects.create(
            event=resale_event,
            code='RESALEBUY',
            max_usages=1,
            redeemed=1,
            valid_until=now() + timedelta(hours=1),
            allow_ignore_quota=True,
            product=ticket_product,
            price_mode='set',
            value=Decimal('200.00'),
            tag=reservation_tag(listing),
        )
        buyer_order = Order.objects.create(
            event=resale_event,
            status=Order.STATUS_PAID,
            expires=now() + timedelta(days=1),
            total=Decimal('200.00'),
            code='BUYER2',
            email='buyer2@example.com',
            datetime=now(),
            locale='en',
        )
        buyer_pos = OrderPosition.objects.create(
            order=buyer_order,
            product=ticket_product,
            price=Decimal('200.00'),
            voucher=voucher,
        )

        complete_resale(listing=listing, buyer_order=buyer_order, buyer_position=buyer_pos)

        seller_order = paid_position.order
        seller_order.refresh_from_db()
        buyer_order.refresh_from_db()
        listing.refresh_from_db()

        assert listing.status == ResaleListing.STATUS_SOLD
        assert listing.fee_amount == Decimal('5.00')
        assert listing.seller_payout == Decimal('195.00')
        # Full-price resale: retain only the processing fee.
        assert seller_order.total == Decimal('5.00')
        assert seller_order.meta_info_data['resale_role'] == RESALE_ROLE_SELLER
        assert seller_order.meta_info_data['resale_listing_id'] == listing.pk
        assert seller_order.meta_info_data['resale_related_order'] == buyer_order.code
        assert buyer_order.meta_info_data['resale_role'] == RESALE_ROLE_BUYER
        assert buyer_order.meta_info_data['resale_listing_id'] == listing.pk
        assert buyer_order.meta_info_data['resale_related_order'] == seller_order.code


@pytest.mark.django_db
@pytest.mark.parametrize('percentage_cap', [False, True])
def test_complete_resale_discounted_retains_paid_minus_payout(
    resale_event, paid_position, ticket_product, percentage_cap
):
    """Discounted asking price: retain paid_credit - payout, not only the fee."""
    with scope(organizer=resale_event.organizer, event=resale_event):
        seller_order = paid_position.order
        OrderPayment.objects.create(
            order=seller_order,
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=Decimal('200.00'),
            provider='manual',
            payment_date=now(),
        )
        if percentage_cap:
            resale_event.settings.set('resale_max_price_mode', 'percent')
            resale_event.settings.set('resale_max_price_percent', Decimal('75.00'))
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('150.00'))
        assert listing.original_price == Decimal('200.00')
        reserve_listing(listing=listing, session_key='buyer-a')
        listing.refresh_from_db()

        voucher = Voucher.objects.create(
            event=resale_event,
            code='RESALEDISC',
            max_usages=1,
            redeemed=1,
            valid_until=now() + timedelta(hours=1),
            allow_ignore_quota=True,
            product=ticket_product,
            price_mode='set',
            value=Decimal('150.00'),
            tag=reservation_tag(listing),
        )
        buyer_order = Order.objects.create(
            event=resale_event,
            status=Order.STATUS_PAID,
            expires=now() + timedelta(days=1),
            total=Decimal('150.00'),
            code='BUYER3',
            email='buyer3@example.com',
            datetime=now(),
            locale='en',
        )
        buyer_pos = OrderPosition.objects.create(
            order=buyer_order,
            product=ticket_product,
            price=Decimal('150.00'),
            voucher=voucher,
        )

        complete_resale(listing=listing, buyer_order=buyer_order, buyer_position=buyer_pos)

        seller_order.refresh_from_db()
        listing.refresh_from_db()

        assert listing.fee_amount == Decimal('5.00')
        assert listing.seller_payout == Decimal('145.00')
        # paid 200 - payout 145 = retain 55 (discount 50 + fee 5)
        assert seller_order.total == Decimal('55.00')
        assert seller_order.status == Order.STATUS_PAID


def _buyer_for_reservation(event, product, listing, code='LATEBUYER'):
    voucher = Voucher.objects.create(
        event=event,
        code=code + 'V',
        max_usages=1,
        redeemed=1,
        valid_until=now() + timedelta(hours=1),
        product=product,
        price_mode='set',
        value=listing.price,
        tag=reservation_tag(listing),
        allow_ignore_quota=True,
    )
    order = Order.objects.create(
        event=event,
        status=Order.STATUS_PAID,
        expires=now() + timedelta(days=1),
        total=listing.price,
        code=code,
        email='buyer@example.invalid',
        datetime=now(),
        locale='en',
    )
    return order, OrderPosition.objects.create(order=order, product=product, price=listing.price, voucher=voucher)


@pytest.mark.django_db
def test_old_reservation_cannot_clear_or_complete_new_same_session_hold(resale_event, paid_position, ticket_product):
    with scope(organizer=resale_event.organizer, event=resale_event):
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('200'))
        previous = reserve_listing(listing=listing, session_key='buyer-a')
        old_order, old_position = _buyer_for_reservation(resale_event, ticket_product, previous)
        ResaleListing.objects.filter(pk=previous.pk).update(reserved_until=now() - timedelta(seconds=1))
        current = reserve_listing(listing=listing, session_key='buyer-a')
        assert previous.reservation_token != current.reservation_token
        release_reservation(listing=previous, session_key='buyer-a')
        current.refresh_from_db()
        assert current.status == ResaleListing.STATUS_RESERVED
        assert current.reservation_token
        with pytest.raises(ResaleError, match='does not hold'):
            complete_resale(listing=current, buyer_order=old_order, buyer_position=old_position)
        paid_position.refresh_from_db()
        assert not paid_position.canceled


@pytest.mark.django_db
def test_expiry_rejected_without_waiting_for_cleanup(resale_event, paid_position, ticket_product):
    with scope(organizer=resale_event.organizer, event=resale_event):
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('200'))
        listing = reserve_listing(listing=listing, session_key='buyer-a')
        order, position = _buyer_for_reservation(resale_event, ticket_product, listing)
        ResaleListing.objects.filter(pk=listing.pk).update(reserved_until=now() - timedelta(seconds=1))
        with pytest.raises(ResaleError, match='reservation is no longer valid'):
            complete_resale(listing=listing, buyer_order=order, buyer_position=position)


@pytest.mark.django_db
def test_seller_metadata_is_not_buyer_payment_metadata(resale_event, paid_position):
    from eventyay.plugins.resale.signals import _listing_ids_from_order

    with scope(organizer=resale_event.organizer, event=resale_event):
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('200'))
        tag_order_resale(paid_position.order, role=RESALE_ROLE_SELLER, listing=listing)
        assert _listing_ids_from_order(paid_position.order) == []


@pytest.mark.django_db
def test_canceled_seller_position_hidden_and_cannot_be_reserved(resale_event, paid_position):
    with scope(organizer=resale_event.organizer, event=resale_event):
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('200'))
        paid_position.canceled = True
        paid_position.save(update_fields=['canceled'])
        assert not available_listings_qs(resale_event).filter(pk=listing.pk).exists()
        with pytest.raises(ResaleError, match='cancelled'):
            reserve_listing(listing=listing, session_key='buyer')


@pytest.mark.django_db
def test_online_checkin_rejects_active_listing_even_if_forced(resale_event, paid_position):
    from eventyay.base.models import CheckinList
    from eventyay.base.services.checkin import CheckInError, perform_checkin

    with scope(organizer=resale_event.organizer, event=resale_event):
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('200'))
        gate = CheckinList.objects.create(event=resale_event, name='Gate', all_products=True)
        with pytest.raises(CheckInError, match='currently listed'):
            perform_checkin(paid_position, gate, {}, force=True)
        withdraw_listing(listing=listing)
        perform_checkin(paid_position, gate, {}, force=True)
        assert paid_position.checkins.exists()


def test_currency_validator_not_shared_across_form_instances():
    usd = ResaleSellForm(data={'price': '1.25', 'confirm': 'on'}, currency='USD')
    jpy = ResaleSellForm(data={'price': '1.25', 'confirm': 'on'}, currency='JPY')
    assert usd.is_valid(), usd.errors
    assert not jpy.is_valid()
    jpy = ResaleSellForm(data={'price': '1.25', 'confirm': 'on'}, currency='JPY')
    usd = ResaleSellForm(data={'price': '1.25', 'confirm': 'on'}, currency='USD')
    assert usd.is_valid(), usd.errors
    assert not jpy.is_valid()


@pytest.mark.django_db
def test_refund_transit_and_later_state_follow_linked_refund(resale_event, paid_position, monkeypatch):
    from eventyay.plugins.resale.services import _refund_seller

    def transit(_self, refund):
        refund.state = OrderRefund.REFUND_STATE_TRANSIT
        refund.save(update_fields=['state'])

    monkeypatch.setattr(ManualPayment, 'execute_refund', transit)
    with scope(organizer=resale_event.organizer, event=resale_event):
        OrderPayment.objects.create(
            order=paid_position.order,
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=Decimal('200'),
            provider='manual',
            payment_date=now(),
        )
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('200'))
        _refund_seller(listing)
        listing.refresh_from_db()
        assert listing.refund_status == ResaleListing.REFUND_PENDING
        assert listing.effective_refund_status == ResaleListing.REFUND_PENDING
        listing.refund.state = OrderRefund.REFUND_STATE_DONE
        listing.refund.save(update_fields=['state'])
        assert listing.effective_refund_status == ResaleListing.REFUND_DONE


@pytest.mark.django_db
def test_refund_exceeding_single_payment_uses_manual_intent(resale_event, paid_position, monkeypatch):
    from eventyay.plugins.resale.services import _refund_seller

    def must_not_call(_self, refund):
        pytest.fail('A provider must not receive a refund above its available payment balance')

    monkeypatch.setattr(ManualPayment, 'execute_refund', must_not_call)
    with scope(organizer=resale_event.organizer, event=resale_event):
        OrderPayment.objects.create(
            order=paid_position.order,
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=Decimal('100'),
            provider='manual',
            payment_date=now(),
        )
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('200'))
        _refund_seller(listing)
        listing.refresh_from_db()
        assert listing.refund.payment_id is None
        assert listing.refund_status == ResaleListing.REFUND_PENDING


@pytest.mark.django_db
def test_repeated_cart_add_reuses_one_voucher_and_position(resale_event, paid_position):
    from types import SimpleNamespace

    from eventyay.base.models import CartPosition
    from eventyay.plugins.resale.views import MarketplaceBuyView

    with scope(organizer=resale_event.organizer, event=resale_event):
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('200'))
        listing = reserve_listing(listing=listing, session_key='buyer')
        request = SimpleNamespace(event=resale_event, sales_channel=None)
        view = MarketplaceBuyView()
        view._add_listing_to_cart(request, listing, 'same-cart')
        view._add_listing_to_cart(request, listing, 'same-cart')
        assert Voucher.objects.filter(event=resale_event, tag=reservation_tag(listing)).count() == 1
        assert CartPosition.objects.filter(event=resale_event, cart_id='same-cart').count() == 1
        with pytest.raises(ResaleError, match='already has a checkout'):
            view._add_listing_to_cart(request, listing, 'other-cart')


@pytest.mark.django_db
def test_active_listing_blocks_ticket_price_change(resale_event, paid_position):
    from eventyay.base.services.orders import OrderChangeManager, OrderError

    with scope(organizer=resale_event.organizer, event=resale_event):
        create_listing(event=resale_event, position=paid_position, price=Decimal('200'))
        manager = OrderChangeManager(paid_position.order, notify=False)
        manager.change_price(paid_position, Decimal('180'))
        with pytest.raises(OrderError, match='Withdraw the active resale listing'):
            manager.commit(check_quotas=False)
        paid_position.refresh_from_db()
        assert paid_position.price == Decimal('200')


@pytest.mark.django_db
def test_order_expiry_releases_only_current_reservation(resale_event, paid_position, ticket_product):
    from eventyay.plugins.resale.signals import release_terminated_order_reservations

    with scope(organizer=resale_event.organizer, event=resale_event):
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('200'))
        old = reserve_listing(listing=listing, session_key='a')
        old_order, _ = _buyer_for_reservation(resale_event, ticket_product, old, code='OLDORDER')
        ResaleListing.objects.filter(pk=old.pk).update(reserved_until=now() - timedelta(seconds=1))
        current = reserve_listing(listing=listing, session_key='b')
        current_order, _ = _buyer_for_reservation(resale_event, ticket_product, current, code='NEWORDER')
        old_order.status = Order.STATUS_EXPIRED
        old_order.save(update_fields=['status'])
        release_terminated_order_reservations(resale_event, order=old_order)
        current.refresh_from_db()
        assert current.status == ResaleListing.STATUS_RESERVED
        current_order.status = Order.STATUS_CANCELED
        current_order.save(update_fields=['status'])
        release_terminated_order_reservations(resale_event, order=current_order)
        current.refresh_from_db()
        assert current.status == ResaleListing.STATUS_AVAILABLE


@pytest.mark.django_db
def test_organizer_overview_availability_and_expiry_history(
    resale_event, paid_position, ticket_product, organizer_client, settings, allow_all_entitlements
):
    from bs4 import BeautifulSoup
    from django.urls import reverse

    from eventyay.base.models import Event

    settings.SITE_URL = 'https://testserver'

    def listing_for(event, product, code):
        order = Order.objects.create(
            event=event,
            status=Order.STATUS_PAID,
            expires=now() + timedelta(days=1),
            total=Decimal('200.00'),
            code=code,
            datetime=now(),
        )
        position = OrderPosition.objects.create(order=order, product=product, price=Decimal('200.00'))
        return create_listing(event=event, position=position, price=Decimal('180.00'))

    def expire(listing, event, session):
        listing = reserve_listing(listing=listing, session_key=session)
        ResaleListing.objects.filter(pk=listing.pk).update(reserved_until=now() - timedelta(seconds=1))
        assert release_expired_reservations(event) == 1

    event = resale_event
    with scope(organizer=event.organizer, event=event):
        active = create_listing(event=event, position=paid_position, price=Decimal('180.00'))
        expire(active, event, 'expired-1')
        expire(active, event, 'expired-2')
        canceled = listing_for(event, ticket_product, 'CANCEL')
        OrderPosition.all.filter(pk=canceled.position_id).update(canceled=True)
        expired = listing_for(event, ticket_product, 'EXPIRE')
        Order.objects.filter(pk=expired.seller_order_id).update(status=Order.STATUS_EXPIRED)
        other = Event.objects.create(
            organizer=event.organizer,
            name='Other event',
            slug='other',
            date_from=now() + timedelta(days=30),
            currency=event.currency,
            locale='en',
            is_public=True,
            live=True,
        )
    with scope(organizer=other.organizer, event=other):
        other.plugins = event.plugins
        other.save(update_fields=['plugins'])
        other.settings.set('resale_enabled', True)
        product = Product.objects.create(event=other, name='Other ticket', default_price=200, admission=True)
        unrelated = listing_for(other, product, 'OTHER')
        expire(unrelated, other, 'expired-other')

    url = reverse(
        'plugins:resale:overview',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    response = organizer_client.get(url)
    assert response.status_code == 200
    counts = response.context['counts']
    assert counts['available'] == 1
    assert counts['unavailable'] == 2
    assert counts['expired_reservations'] == 2
    assert counts['reserved'] == 0
    assert {listing.pk for listing in response.context['listings']} == {active.pk, canceled.pk, expired.pk}
    soup = BeautifulSoup(response.content, 'html.parser')
    rows = {
        row.select('td')[3].get_text(strip=True): row.select_one('td .label').get_text(strip=True)
        for row in soup.select('.resale-table tbody tr')
    }
    assert rows == {'SELLER1': 'Available', 'CANCEL': 'Unavailable', 'EXPIRE': 'Unavailable'}
    for status, expected in [('available', {active.pk}), ('unavailable', {canceled.pk, expired.pk})]:
        response = organizer_client.get(url, {'status': status})
        assert response.status_code == 200
        assert {listing.pk for listing in response.context['listings']} == expected
        assert response.context['counts']['expired_reservations'] == 2
    with scope(organizer=event.organizer, event=event):
        canceled.refresh_from_db()
        expired.refresh_from_db()
        assert canceled.status == expired.status == ResaleListing.STATUS_AVAILABLE
        assert set(available_listings_qs(event).values_list('pk', flat=True)) == {active.pk}


@pytest.mark.django_db
@pytest.mark.parametrize('can_change_settings', [False, True])
def test_organizer_overview_settings_permission(
    resale_event, organizer_client, team, can_change_settings, settings, allow_all_entitlements
):
    from bs4 import BeautifulSoup
    from django.urls import reverse

    settings.SITE_URL = 'https://testserver'
    event = resale_event
    with scope(organizer=event.organizer, event=event):
        event.settings.set('resale_enabled', False)
        team.can_change_event_settings = can_change_settings
        team.can_change_orders = False
        team.save(update_fields=['can_change_event_settings', 'can_change_orders'])
    kwargs = {'organizer': event.organizer.slug, 'event': event.slug}
    response = organizer_client.get(reverse('plugins:resale:overview', kwargs=kwargs))
    assert response.status_code == 200
    assert response.context['can_change_resale_settings'] is can_change_settings
    soup = BeautifulSoup(response.content, 'html.parser')
    links = soup.select(f'.resale-overview a[href="{reverse("plugins:resale:settings", kwargs=kwargs)}"]')
    assert len(links) == (3 if can_change_settings else 0)
    assert not soup.select('.resale-overview form button')


@pytest.mark.django_db
def test_resale_service_scope_outside_request(resale_event, paid_position):
    # A management task or signal need not have the request's scope set.
    with pytest.raises(ScopeError):
        OrderPosition.objects.filter(pk=paid_position.pk).exists()
    listing = create_listing(event=resale_event, position=paid_position, price=Decimal('180.00'))
    assert is_position_eligible(resale_event, paid_position, ignore_listing=listing)[0]
    reserved = reserve_listing(listing=listing, session_key='outside-request')
    assert reserved.status == ResaleListing.STATUS_RESERVED
    available = release_reservation(listing=reserved)
    assert available.status == ResaleListing.STATUS_AVAILABLE
    assert withdraw_listing(listing=available).status == ResaleListing.STATUS_WITHDRAWN
    assert get_scope().get('organizer') is None


@pytest.mark.django_db
def test_resale_service_scope_event_isolation(resale_event, paid_position):
    other_org = Organizer.objects.create(name='Another organizer', slug='otherrscope')
    foreign_event = Event.objects.create(
        organizer=other_org,
        name='Foreign event',
        slug='foreign',
        date_from=resale_event.date_from,
        currency=resale_event.currency,
        locale='en',
        is_public=True,
        live=True,
    )
    sibling_event = Event.objects.create(
        organizer=resale_event.organizer,
        name='Sibling event',
        slug='sibling',
        date_from=resale_event.date_from,
        currency=resale_event.currency,
        locale='en',
        is_public=True,
        live=True,
    )
    for event in (foreign_event, sibling_event):
        with scope(organizer=event.organizer, event=event):
            event.plugins = resale_event.plugins
            event.save(update_fields=['plugins'])
            event.settings.set('resale_enabled', True)
            product = Product.objects.create(
                event=event, name='Other ticket', admission=True, default_price=Decimal('200')
            )
            other_order = Order.objects.create(
                event=event,
                status=Order.STATUS_PAID,
                expires=now() + timedelta(days=1),
                total=Decimal('200'),
                email='buyer@example.com',
                datetime=now(),
                locale='en',
            )
            other_position = OrderPosition.objects.create(order=other_order, product=product, price=Decimal('200'))
        assert not is_position_eligible(event, paid_position)[0]
        with pytest.raises(OrderPosition.DoesNotExist):
            create_listing(event=event, position=paid_position, price=Decimal('180'))
        other = create_listing(event=event, position=other_position, price=Decimal('180'))
        hold = reserve_listing(listing=other, session_key='other-buyer')
        ResaleListing.objects.filter(pk=hold.pk).update(reserved_until=now() - timedelta(minutes=1))
        original = (
            create_listing(event=resale_event, position=paid_position, price=Decimal('180'))
            if not ResaleListing.objects.filter(position=paid_position).exists()
            else ResaleListing.objects.get(position=paid_position)
        )
        assert set(available_listings_qs(resale_event).values_list('pk', flat=True)) == {original.pk}
        hold.refresh_from_db()
        assert hold.status == ResaleListing.STATUS_RESERVED
        with pytest.raises(ResaleError):
            complete_resale(listing=original, buyer_order=other_order, buyer_position=other_position)
        assert release_expired_reservations(event) == 1
        hold.refresh_from_db()
        assert hold.status == ResaleListing.STATUS_AVAILABLE
    assert get_scope().get('organizer') is None


@pytest.mark.django_db
def test_resale_paid_callback_scope_restoration(resale_event, paid_position, ticket_product, monkeypatch):
    from eventyay.plugins.resale import signals

    listing = create_listing(event=resale_event, position=paid_position, price=Decimal('180'))
    listing = reserve_listing(listing=listing, session_key='for-callback')
    with scope(organizer=resale_event.organizer, event=resale_event):
        order, position = _buyer_for_reservation(resale_event, ticket_product, listing)
    calls = []

    def fake_complete_resale(**kwargs):
        assert get_scope()['organizer'] == resale_event.organizer
        assert get_scope()['event'] == resale_event
        assert OrderPosition.objects.filter(pk=position.pk).exists()
        calls.append(kwargs)

    monkeypatch.setattr(signals, 'complete_resale', fake_complete_resale)
    signals.complete_resale_on_payment(sender=resale_event, order=order)
    assert len(calls) == 1
    assert calls[0] == {'listing': listing, 'buyer_order': order, 'buyer_position': position}
    assert get_scope().get('organizer') is None
    with scope(organizer=resale_event.organizer, event=resale_event, extra='preserve'):
        previous = get_scope().copy()
        signals.complete_resale_on_payment(sender=resale_event, order=order)
        assert get_scope() == previous
    assert len(calls) == 2
    wrong_event = Event.objects.create(
        organizer=resale_event.organizer,
        name='Wrong sender',
        slug='wrong-sender',
        date_from=resale_event.date_from,
        currency=resale_event.currency,
        locale='en',
    )
    signals.complete_resale_on_payment(sender=wrong_event, order=order)
    assert len(calls) == 2


@pytest.mark.django_db
def test_configurable_resale_price_cap_settings_and_seller(
    resale_event, paid_position, organizer_client, client, team, settings, allow_all_entitlements
):
    from django.urls import reverse

    settings.SITE_URL = 'https://testserver'
    event = resale_event
    order = paid_position.order
    with scope(organizer=event.organizer, event=event):
        event.live = True
        event.tickets_published = True
        event.save(update_fields=['live', 'tickets_published'])
        event.settings.set('require_registered_account_for_tickets', False)
        team.can_change_event_settings = True
        team.save(update_fields=['can_change_event_settings'])

    settings_url = reverse('plugins:resale:settings', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    payload = {
        'resale_enabled': 'on',
        'resale_fee_mode': 'fixed',
        'resale_fee_fixed': '5.00',
        'resale_fee_percent': '0.00',
        'resale_max_price_mode': 'percent',
        'resale_max_price_percent': '75.00',
        'resale_reservation_minutes': '30',
    }
    response = organizer_client.get(settings_url)
    assert response.status_code == 200
    assert response.context['form'].initial['resale_max_price_mode'] == 'original'
    for invalid in ('', '0', '-1', '101', 'NaN', 'Infinity'):
        response = organizer_client.post(settings_url, {**payload, 'resale_max_price_percent': invalid})
        assert response.status_code == 200
        assert 'resale_max_price_percent' in response.context['form'].errors
    for invalid in ('', 'unknown'):
        response = organizer_client.post(settings_url, {**payload, 'resale_max_price_mode': invalid})
        assert response.status_code == 200
        assert 'resale_max_price_mode' in response.context['form'].errors
    assert organizer_client.post(settings_url, payload).status_code == 302
    with scope(organizer=event.organizer, event=event):
        event = Event.objects.get(pk=event.pk)
        assert event.settings.get('resale_max_price_mode') == 'percent'
        assert event.settings.get('resale_max_price_percent') == Decimal('75.00')
        team.can_change_event_settings = False
        team.save(update_fields=['can_change_event_settings'])
    assert organizer_client.post(settings_url, {**payload, 'resale_max_price_percent': '50'}).status_code == 403

    client.logout()
    sell_url = f'/{event.organizer.slug}/{event.slug}/order/{order.code}/{order.secret}/resale/sell/{paid_position.pk}/'
    response = client.get(sell_url)
    assert response.status_code == 200
    assert response.context['original_price'] == Decimal('200')
    assert response.context['form'].initial['price'] == Decimal('150')
    assert response.context['max_price'] == Decimal('150')
    assert response.context['fee'] == Decimal('5')
    assert response.context['payout'] == Decimal('145')
    for invalid in ('150.01', 'NaN', 'Infinity'):
        response = client.post(sell_url, {'price': invalid, 'confirm': 'on'})
        assert response.status_code == 200
        assert 'price' in response.context['form'].errors
        assert response.context['payout'] is None
        assert not ResaleListing.objects.filter(position=paid_position).exists()
    assert client.post(sell_url, {'price': '150', 'confirm': 'on'}).status_code == 302
    listing = ResaleListing.objects.get(position=paid_position)
    assert listing.price == Decimal('150')
    assert listing.original_price == Decimal('200')
    assert listing.seller_payout == Decimal('145')


@pytest.mark.django_db
def test_resale_cap_rounds_down_and_preserves_agreed_price(resale_event, paid_position, ticket_product):
    from eventyay.plugins.resale.services import max_allowed_price

    event = resale_event
    with scope(organizer=event.organizer, event=event):
        assert max_allowed_price(paid_position) == Decimal('200')
        event.currency = 'JPY'
        event.save(update_fields=['currency'])
        event.settings.set('resale_max_price_mode', 'percent')
        event.settings.set('resale_max_price_percent', Decimal('75.25'))
        assert max_allowed_price(paid_position) == Decimal('150')
        for invalid in ('150.01', 'NaN', 'Infinity', '0.01'):
            with pytest.raises(ResaleError):
                create_listing(event=event, position=paid_position, price=Decimal(invalid))

        listing = create_listing(event=event, position=paid_position, price=Decimal('150'))
        assert listing.original_price == Decimal('200')
        assert listing.seller_payout == Decimal('145')
        event.settings.set('resale_max_price_percent', Decimal('50'))
        assert reserve_listing(listing=listing, session_key='buyer').price == Decimal('150')
        listing = release_reservation(listing=listing)
        withdraw_listing(listing=listing)
        paid_position.refresh_from_db()
        with pytest.raises(ResaleError):
            create_listing(event=event, position=paid_position, price=Decimal('101'))
        relisted = create_listing(event=event, position=paid_position, price=Decimal('100'))
        assert relisted.pk == listing.pk
        assert relisted.original_price == Decimal('200')
        assert relisted.seller_payout == Decimal('95')

        withdraw_listing(listing=relisted)
        for invalid in ('0', '101', 'NaN', 'Infinity', 'broken'):
            event.settings.set('resale_max_price_percent', invalid)
            assert max_allowed_price(paid_position) == 0
            with pytest.raises(ResaleError):
                create_listing(event=event, position=paid_position, price=Decimal('1'))
        event.settings.set('resale_max_price_percent', Decimal('0.01'))
        assert max_allowed_price(paid_position) == 0
        with pytest.raises(ResaleError):
            create_listing(event=event, position=paid_position, price=Decimal('1'))
        event.settings.set('resale_max_price_mode', 'unknown')
        assert max_allowed_price(paid_position) == 0


@pytest.mark.django_db
def test_seller_position_cancellation_withdraws_available_listing_after_commit(
    resale_event, paid_position, ticket_product, django_capture_on_commit_callbacks
):
    from django.db import transaction

    from eventyay.base.services.orders import OrderChangeManager

    with scope(organizer=resale_event.organizer, event=resale_event):
        listing = create_listing(event=resale_event, position=paid_position, price=Decimal('180'))
        order = paid_position.order
        sibling = OrderPosition.objects.create(order=order, product=ticket_product, price=Decimal('200'))
        order.total = Decimal('400')
        order.save(update_fields=['total'])
        OrderPayment.objects.create(
            order=order, state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=order.total, provider='manual', payment_date=now(),
        )
        unaffected = create_listing(event=resale_event, position=sibling, price=Decimal('180'))

        # A rollback must neither cancel the ticket nor withdraw its listing.
        with django_capture_on_commit_callbacks(execute=True):
            with pytest.raises(RuntimeError):
                with transaction.atomic():
                    change = OrderChangeManager(order, notify=False)
                    change.cancel(paid_position)
                    change.commit(check_quotas=False)
                    raise RuntimeError('rollback')
        listing.refresh_from_db()
        paid_position.refresh_from_db()
        order.refresh_from_db()
        assert not paid_position.canceled
        assert listing.status == ResaleListing.STATUS_AVAILABLE

        with django_capture_on_commit_callbacks(execute=True):
            change = OrderChangeManager(order, notify=False)
            change.cancel(paid_position)
            change.commit(check_quotas=False)
            listing.refresh_from_db()
            assert listing.status == ResaleListing.STATUS_AVAILABLE

        listing.refresh_from_db()
        unaffected.refresh_from_db()
        assert listing.status == ResaleListing.STATUS_WITHDRAWN
        assert listing.withdrawn_at is not None
        assert unaffected.status == ResaleListing.STATUS_AVAILABLE
        assert not available_listings_qs(resale_event).filter(pk=listing.pk).exists()

        # Reinstating a canceled position must not silently list it again.
        paid_position.refresh_from_db()
        order.refresh_from_db()
        with django_capture_on_commit_callbacks(execute=True):
            change = OrderChangeManager(order, notify=False)
            change.reinstate(paid_position)
            change.commit(check_quotas=False)
        listing.refresh_from_db()
        assert listing.status == ResaleListing.STATUS_WITHDRAWN
        relisted = create_listing(event=resale_event, position=paid_position, price=Decimal('170'))
        assert relisted.pk == listing.pk
        assert relisted.status == ResaleListing.STATUS_AVAILABLE
        assert relisted.withdrawn_at is None


@pytest.mark.django_db
def test_seller_whole_order_cancellation_reactivation_and_scope(
    resale_event, paid_position, django_capture_on_commit_callbacks
):
    from eventyay.base.services.orders import _cancel_order, reactivate_order
    from eventyay.plugins.resale.signals import withdraw_canceled_seller_order_listings

    event = resale_event
    with scope(organizer=event.organizer, event=event):
        listing = create_listing(event=event, position=paid_position, price=Decimal('180'))
        order = paid_position.order
        OrderPayment.objects.create(
            order=order, state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=order.total, provider='manual', payment_date=now(),
        )
        other = Event.objects.create(
            organizer=event.organizer, name='Other', slug='other', date_from=now() + timedelta(days=30),
            currency=event.currency, locale='en', is_public=True, live=True,
        )

        with django_capture_on_commit_callbacks(execute=True):
            _cancel_order(order, send_mail=False, cancel_invoice=False)
            # The signal's sender must match the order even if another event is enabled.
            withdraw_canceled_seller_order_listings(other, order=order)
        listing.refresh_from_db()
        order.refresh_from_db()
        assert order.status == Order.STATUS_CANCELED
        assert listing.status == ResaleListing.STATUS_WITHDRAWN

        with django_capture_on_commit_callbacks(execute=True):
            reactivate_order(order, force=True)
        listing.refresh_from_db()
        order.refresh_from_db()
        assert order.status == Order.STATUS_PAID
        assert listing.status == ResaleListing.STATUS_WITHDRAWN
        assert create_listing(event=event, position=paid_position, price=Decimal('170')).pk == listing.pk


@pytest.mark.django_db
def test_seller_cancellation_callback_preserves_reservation_and_sold_listing(
    resale_event, paid_position, ticket_product, django_capture_on_commit_callbacks
):
    from eventyay.base.services.orders import _cancel_order
    from eventyay.plugins.resale.services import withdraw_canceled_seller_listings

    with scope(organizer=resale_event.organizer, event=resale_event):
        order = paid_position.order
        OrderPayment.objects.create(
            order=order, state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=order.total, provider='manual', payment_date=now(),
        )
        listing = reserve_listing(
            listing=create_listing(event=resale_event, position=paid_position, price=Decimal('180')),
            session_key='buyer',
        )
        buyer, buyer_position = _buyer_for_reservation(resale_event, ticket_product, listing)
        token = listing.reservation_token

        # Ordinary seller cancellation leaves an outstanding buyer hold intact;
        # this change must not erase recovery evidence or try to refund a buyer.
        with django_capture_on_commit_callbacks(execute=True):
            _cancel_order(order, send_mail=False, cancel_invoice=False)
        listing.refresh_from_db()
        assert listing.status == ResaleListing.STATUS_RESERVED
        assert listing.reservation_token == token
        assert buyer_position.voucher.tag == reservation_tag(listing)

        # The legitimate resale cancellation path must leave its completed
        # listing SOLD even though it emits the same seller-cancellation signal.
        from eventyay.base.services.orders import reactivate_order

        reactivate_order(order, force=True)
        with django_capture_on_commit_callbacks(execute=True):
            complete_resale(listing=listing, buyer_order=buyer, buyer_position=buyer_position)
        listing.refresh_from_db()
        assert listing.status == ResaleListing.STATUS_SOLD
        assert listing.buyer_order_id == buyer.pk
        assert listing.buyer_position_id == buyer_position.pk
        withdraw_canceled_seller_listings(resale_event, order.pk)
        listing.refresh_from_db()
        assert listing.status == ResaleListing.STATUS_SOLD
