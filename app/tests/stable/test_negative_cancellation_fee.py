from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled
from rest_framework.test import APIClient

from eventyay.base.models import Order, Product
from eventyay.base.models.orders import OrderFee, OrderPayment
from eventyay.base.services.orders import OrderError, _cancel_order


pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures('allow_all_entitlements')]


@pytest.fixture
def token_client(team):
    api_client = APIClient()
    token = team.tokens.create(name='test')
    api_client.credentials(HTTP_AUTHORIZATION='Token ' + token.token)
    return api_client


@pytest.fixture
def order(event):
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Ticket', default_price=Decimal('14.00'), admission=True)
        order = Order.objects.create(
            code='FOO',
            event=event,
            email='dummy@dummy.test',
            status=Order.STATUS_PENDING,
            locale='en',
            datetime=now(),
            expires=now() + timedelta(days=10),
            total=Decimal('14.00'),
        )
        order.positions.create(product=product, price=Decimal('14.00'), positionid=1)
    return order


def mark_canceled_url(organizer, event, order):
    return f'/api/v1/organizers/{organizer.slug}/events/{event.slug}/orders/{order.code}/mark_canceled/'


def test_mark_canceled_negative_fee_paid_order(token_client, organizer, event, order):
    with scopes_disabled():
        order.status = Order.STATUS_PAID
        order.save()
        order.payments.create(state=OrderPayment.PAYMENT_STATE_CONFIRMED, amount=order.total)
    resp = token_client.post(
        mark_canceled_url(organizer, event, order),
        data={'cancellation_fee': '-5.00'},
    )
    assert resp.status_code == 400
    assert resp.data == {'detail': 'The cancellation fee cannot be negative.'}
    with scopes_disabled():
        order.refresh_from_db()
        assert order.status == Order.STATUS_PAID
        assert order.total == Decimal('14.00')
        assert not order.fees.filter(fee_type=OrderFee.FEE_TYPE_CANCELLATION).exists()
        assert not order.positions.filter(canceled=True).exists()


def test_mark_canceled_negative_fee_pending_order(token_client, organizer, event, order):
    resp = token_client.post(
        mark_canceled_url(organizer, event, order),
        data={'cancellation_fee': '-5.00'},
    )
    assert resp.status_code == 400
    assert resp.data == {'detail': 'The cancellation fee cannot be negative.'}
    with scopes_disabled():
        order.refresh_from_db()
        assert order.status == Order.STATUS_PENDING
        assert order.total == Decimal('14.00')
        assert not order.fees.filter(fee_type=OrderFee.FEE_TYPE_CANCELLATION).exists()


def test_cancel_order_negative_fee_raises(order):
    with scopes_disabled():
        with pytest.raises(OrderError, match='The cancellation fee cannot be negative'):
            _cancel_order(order, cancellation_fee=Decimal('-5.00'), send_mail=False)
        order.refresh_from_db()
        assert order.status == Order.STATUS_PENDING
        assert order.total == Decimal('14.00')
