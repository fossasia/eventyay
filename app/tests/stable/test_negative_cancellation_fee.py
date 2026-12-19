from decimal import Decimal

import pytest
from django_scopes import scope

from eventyay.base.models import Order, OrderPosition
from eventyay.base.models.organizer import TeamAPIToken
from eventyay.base.services.orders import OrderError, cancel_order
from tests.testutils.bulk_refunds import create_paid_order, create_unpaid_order


pytestmark = pytest.mark.django_db


def _status_and_total(event, order):
    with scope(event=event, organizer=event.organizer):
        order = Order.objects.get(pk=order.pk)
        return order.status, order.total


@pytest.mark.parametrize('fee', [Decimal('-5.00'), '-5.00'])
def test_cancel_order_rejects_negative_fee(event, fee):
    order = create_paid_order(event, code='NEGFE1', amount='14.00')

    with pytest.raises(OrderError, match='cannot be negative'):
        cancel_order(order.pk, cancellation_fee=fee, send_mail=False)

    assert _status_and_total(event, order) == (Order.STATUS_PAID, Decimal('14.00'))


def test_api_mark_canceled_rejects_negative_fee(event, team, client, allow_all_entitlements):
    paid = create_paid_order(event, code='NEGFE2', amount='14.00')
    pending = create_unpaid_order(event, code='NEGFE3', amount='14.00')
    with scope(event=event, organizer=event.organizer):
        OrderPosition.objects.create(order=pending, product=paid.positions.get().product, price=Decimal('14.00'))
    token = TeamAPIToken.objects.create(team=team, name='Token')

    for order, status in ((paid, Order.STATUS_PAID), (pending, Order.STATUS_PENDING)):
        response = client.post(
            f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/{order.code}/mark_canceled/',
            {'cancellation_fee': '-5.00', 'send_email': False},
            content_type='application/json',
            HTTP_AUTHORIZATION=f'Token {token.token}',
        )
        assert response.status_code == 400
        assert 'cannot be negative' in response.json()['detail']
        assert _status_and_total(event, order) == (status, Decimal('14.00'))


def test_api_mark_canceled_accepts_valid_fee(event, team, client, allow_all_entitlements):
    order = create_paid_order(event, code='NEGFE4', amount='14.00')
    token = TeamAPIToken.objects.create(team=team, name='Token')

    response = client.post(
        f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/{order.code}/mark_canceled/',
        {'cancellation_fee': '5.00', 'send_email': False},
        content_type='application/json',
        HTTP_AUTHORIZATION=f'Token {token.token}',
    )

    assert response.status_code == 200
    assert _status_and_total(event, order) == (Order.STATUS_PAID, Decimal('5.00'))
