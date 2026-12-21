from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils.timezone import now
from django_scopes import scopes_disabled

from eventyay.base.models import Event, Order, OrderPosition, Organizer, Product
from eventyay.base.models.orders import OrderPayment
from eventyay.base.services.anonymize import lock_order_for_identity_edit
from eventyay.base.services.orders import cancel_order_positions


@pytest.fixture
def paid_order(db):
    with scopes_disabled():
        organizer = Organizer.objects.create(name='Dummy', slug='dummy')
        event = Event.objects.create(
            organizer=organizer,
            name='Dummy',
            slug='dummy',
            date_from=now(),
            plugins='eventyay.plugins.banktransfer',
        )
        event.settings.cancel_allow_user = True
        event.settings.cancel_allow_user_paid = True
        event.settings.allow_modifications = 'order'
        order = Order.objects.create(
            code='FOO',
            event=event,
            email='dummy@dummy.test',
            status=Order.STATUS_PAID,
            locale='en',
            datetime=now(),
            expires=now() + timedelta(days=10),
            total=Decimal('46.00'),
        )
        order.payments.create(
            provider='banktransfer',
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=order.total,
        )
        product = Product.objects.create(
            event=event, name='Ticket', default_price=Decimal('23.00'), admission=True
        )
        positions = [
            OrderPosition.objects.create(order=order, product=product, price=Decimal('23.00'), positionid=i)
            for i in (1, 2)
        ]
    return order, positions


@pytest.mark.django_db
def test_lock_order_works_with_scopes_disabled(paid_order):
    order, _ = paid_order
    with scopes_disabled():
        assert lock_order_for_identity_edit(order).pk == order.pk


@pytest.mark.django_db
def test_partial_cancel_task_cancels_selected_ticket(paid_order):
    order, positions = paid_order
    # The Celery task runs with scopes disabled, like in production.
    cancel_order_positions.apply(args=(order.pk, [positions[0].pk]), kwargs={'try_auto_refund': True}).get()
    with scopes_disabled():
        positions[0].refresh_from_db()
        positions[1].refresh_from_db()
    assert positions[0].canceled
    assert not positions[1].canceled
