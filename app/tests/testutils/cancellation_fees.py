from decimal import Decimal

import pytest
from django_scopes import scope

from eventyay.base.models import Order, Product
from eventyay.base.models.orders import OrderPayment


@pytest.fixture
def cancellation_order_factory(event):
    event.plugins = 'eventyay.plugins.banktransfer'
    event.save(update_fields=['plugins'])

    def create_order(prices=('10.00', '10.00'), percentage='10.00', fixed='2.00', extra_fees=()):
        event.settings.cancel_allow_user_paid = True
        event.settings.cancel_allow_user_paid_keep = Decimal(fixed)
        event.settings.cancel_allow_user_paid_keep_percentage = Decimal(percentage)
        event.settings.cancel_allow_user_paid_keep_fees = False
        total = sum(Decimal(price) for price in prices) + sum(Decimal(value) for _, value in extra_fees)
        order = event.orders.create(
            email='alex@example.test',
            status=Order.STATUS_PAID,
            locale='en',
            total=total,
        )
        ticket = Product.objects.create(event=event, name='Ticket', default_price=Decimal('10.00'), admission=True)
        quota = event.quotas.create(name='Tickets', size=100)
        quota.products.add(ticket)
        for positionid, price in enumerate(prices, start=1):
            order.positions.create(product=ticket, price=Decimal(price), positionid=positionid)
        for fee_type, value in extra_fees:
            order.fees.create(fee_type=fee_type, value=Decimal(value))
        order.payments.create(
            provider='banktransfer',
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=total,
        )
        return order

    with scope(organizer=event.organizer, event=event):
        yield create_order


@pytest.fixture
def paid_cancellation_order(cancellation_order_factory):
    return cancellation_order_factory()
