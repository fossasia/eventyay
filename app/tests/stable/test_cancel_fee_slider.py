import datetime
import json
from decimal import Decimal

import pytest
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Event, Order, OrderPayment, OrderPosition, Organizer, Product, Quota


def _make_paid_order(total=Decimal('23.00'), base_fee=Decimal('0.00'), step=Decimal('10.00')):
    with scopes_disabled():
        orga = Organizer.objects.create(name='Slider Org', slug='slider-org')
        event = Event.objects.create(
            organizer=orga,
            name='Slider Event',
            slug='slider-event',
            currency='INR',
            date_from=now() + datetime.timedelta(days=30),
            live=True,
            tickets_published=True,
            private_testmode=False,
        )
        event.settings.cancel_allow_user_paid = True
        event.settings.cancel_allow_user_paid_keep = base_fee
        event.settings.cancel_allow_user_paid_adjust_fees = True
        event.settings.cancel_allow_user_paid_adjust_fees_step = step
        event.settings.require_registered_account_for_tickets = False
        event.settings.payment_manual = True

        product = Product.objects.create(event=event, name='Ticket', default_price=total)
        quota = Quota.objects.create(event=event, name='Main', size=10)
        quota.products.add(product)

        order = Order.objects.create(
            event=event,
            email='attendee@example.com',
            status=Order.STATUS_PAID,
            datetime=now(),
            expires=now() + datetime.timedelta(days=7),
            total=total,
            locale='en',
        )
        OrderPosition.objects.create(
            order=order,
            product=product,
            price=total,
            tax_rate=Decimal('0.00'),
            tax_value=Decimal('0.00'),
        )
        OrderPayment.objects.create(
            order=order,
            local_id=1,
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=total,
            provider='manual',
            payment_date=now(),
        )
        return orga, event, order


@pytest.mark.django_db
def test_cancel_fee_slider_ticks_no_duplicate_base_and_includes_endpoints(client):
    orga, event, order = _make_paid_order(total=Decimal('23.00'), base_fee=Decimal('0.00'), step=Decimal('10.00'))
    url = f'/{orga.slug}/{event.slug}/order/{order.code}/{order.secret}/cancel'

    # Non-divisible max: no duplicate base fee, includes both endpoints
    response = client.get(url)
    assert response.status_code == 200
    assert json.loads(response.context['ticks']) == [0.0, 10.0, 20.0, 23.0]

    # Divisible max: no duplicate base fee or max
    event.settings.cancel_allow_user_paid_adjust_fees_step = Decimal('11.50')
    response = client.get(url)
    assert response.status_code == 200
    assert json.loads(response.context['ticks']) == [0.0, 11.5, 23.0]

    # Base fee equals maximum: single valid tick
    event.settings.cancel_allow_user_paid_keep = Decimal('23.00')
    event.settings.cancel_allow_user_paid_adjust_fees_step = Decimal('10.00')
    response = client.get(url)
    assert response.status_code == 200
    assert json.loads(response.context['ticks']) == [23.0]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('total', 'submitted'),
    [
        (Decimal('95.00'), '95.00'),
        (Decimal('95.37'), '95.37'),
    ],
)
def test_cancel_fee_slider_unaligned_max_accepted(client, total, submitted):
    orga, event, order = _make_paid_order(total=total, base_fee=Decimal('0.00'), step=Decimal('10.00'))
    response = client.post(
        f'/{orga.slug}/{event.slug}/order/{order.code}/{order.secret}/cancel/do',
        {'cancel_fee': submitted},
        follow=True,
    )
    assert response.status_code == 200
    assert 'You chose an invalid cancellation fee.' not in response.content.decode()
    order.refresh_from_db()
    assert order.status == Order.STATUS_PAID
    assert order.total == Decimal(submitted)
    with scope(organizer=orga, event=event):
        assert list(order.fees.values_list('fee_type', 'value')) == [('cancellation', Decimal(submitted))]


@pytest.mark.django_db
@pytest.mark.parametrize('bad_value', ['8.00', '2.00', '23.01', '', 'abc'])
def test_cancel_fee_slider_invalid_and_out_of_range_rejected(client, bad_value):
    orga, event, order = _make_paid_order(total=Decimal('23.00'), base_fee=Decimal('3.00'), step=Decimal('10.00'))
    response = client.post(
        f'/{orga.slug}/{event.slug}/order/{order.code}/{order.secret}/cancel/do',
        {'cancel_fee': bad_value},
        follow=True,
    )
    assert response.status_code == 200
    assert 'You chose an invalid cancellation fee.' in response.content.decode()
    order.refresh_from_db()
    assert order.status == Order.STATUS_PAID
    assert order.total == Decimal('23.00')
    with scope(organizer=orga, event=event):
        assert order.fees.count() == 0
        assert order.refunds.count() == 0
