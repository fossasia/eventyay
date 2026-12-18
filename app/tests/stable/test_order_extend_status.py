from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Order, OrderPosition
from eventyay.base.services.orders import OrderError, extend_order


pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures('allow_all_entitlements')]


@pytest.fixture
def token_client(team):
    from rest_framework.test import APIClient

    api_client = APIClient()
    token = team.tokens.create(name='Order extend token')
    api_client.credentials(HTTP_AUTHORIZATION='Token ' + token.token)
    return api_client


@pytest.fixture
def item(event):
    with scope(organizer=event.organizer, event=event):
        return event.products.create(name='Ticket', default_price=Decimal('23.00'))


@pytest.fixture
def quota(event, item):
    with scope(organizer=event.organizer, event=event):
        q = event.quotas.create(name='Ticket quota', size=1)
        q.products.add(item)
        return q


@pytest.fixture
def order(event, item, quota):
    with scope(organizer=event.organizer, event=event):
        o = Order.objects.create(
            code='EXTND',
            event=event,
            email='customer@example.com',
            status=Order.STATUS_PENDING,
            datetime=now() - timedelta(days=2),
            expires=now() + timedelta(days=1),
            total=Decimal('23.00'),
        )
        OrderPosition.objects.create(order=o, product=item, price=Decimal('23.00'))
        return o


def extend_url(order):
    return f'/api/v1/organizers/{order.event.organizer.slug}/events/{order.event.slug}/orders/{order.code}/extend/'


def new_deadline():
    return (now() + timedelta(days=20)).date()


@pytest.mark.parametrize('status', [Order.STATUS_PAID, Order.STATUS_CANCELED])
@pytest.mark.parametrize('force', [False, True])
def test_api_extend_refused_for_paid_and_cancelled(token_client, order, status, force):
    order.status = status
    order.save()
    old_expires = order.expires

    resp = token_client.post(
        extend_url(order), format='json', data={'expires': new_deadline().isoformat(), 'force': force}
    )

    assert resp.status_code == 400
    assert resp.data == {'detail': 'This action is only allowed for pending orders.'}
    order.refresh_from_db()
    assert order.status == status
    assert order.expires == old_expires


def test_api_extend_pending_changes_deadline(token_client, order):
    deadline = new_deadline()

    resp = token_client.post(extend_url(order), format='json', data={'expires': deadline.isoformat()})

    assert resp.status_code == 200
    order.refresh_from_db()
    assert order.status == Order.STATUS_PENDING
    assert order.expires.date() == deadline


def test_api_extend_expired_with_quota_left(token_client, order):
    order.status = Order.STATUS_EXPIRED
    order.save()
    deadline = new_deadline()

    resp = token_client.post(extend_url(order), format='json', data={'expires': deadline.isoformat()})

    assert resp.status_code == 200
    order.refresh_from_db()
    assert order.status == Order.STATUS_PENDING
    assert order.expires.date() == deadline


@pytest.mark.parametrize('force', [False, True])
def test_api_extend_expired_with_quota_full(token_client, order, quota, force):
    order.status = Order.STATUS_EXPIRED
    order.save()
    quota.size = 0
    quota.save()
    old_expires = order.expires

    resp = token_client.post(
        extend_url(order), format='json', data={'expires': new_deadline().isoformat(), 'force': force}
    )

    order.refresh_from_db()
    if force:
        assert resp.status_code == 200
        assert order.status == Order.STATUS_PENDING
    else:
        assert resp.status_code == 400
        assert order.status == Order.STATUS_EXPIRED
        assert order.expires == old_expires


@pytest.mark.parametrize('status', [Order.STATUS_PAID, Order.STATUS_CANCELED])
def test_extend_order_service_refuses_paid_and_cancelled(order, status):
    order.status = status
    order.save()

    with scope(organizer=order.event.organizer, event=order.event):
        with pytest.raises(OrderError):
            extend_order(order, now() + timedelta(days=20), force=True)

    order.refresh_from_db()
    assert order.status == status
    assert not order.all_logentries().filter(action_type='eventyay.event.order.expirychanged').exists()
