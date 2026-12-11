from unittest.mock import patch

import pytest
from django.test import override_settings
from django_scopes import scope

from eventyay.base.models import Order
from eventyay.base.payment import GiftCardPayment


@pytest.fixture
def paid_order(event):
    with scope(event=event, organizer=event.organizer):
        order = Order.objects.create(event=event, status=Order.STATUS_PAID, total=10)
        order.payments.create(provider='manual', amount=10, state='confirmed')
        yield order


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize(
    'refund_methods,shown',
    [
        # Only "Create a new gift card": nothing to split across.
        (['giftcard'], False),
        # "Manual refund" and "Transfer to other order".
        (['manual'], True),
        (['giftcard', 'manual'], True),
    ],
)
def test_split_refund_option_needs_two_refund_methods(organizer_client, paid_order, refund_methods, shown):
    event = paid_order.event
    event.settings.refund_original_method = False
    event.settings.refund_methods = refund_methods
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{paid_order.code}/refund'
    preview = organizer_client.post(url, {'start-mode': 'full', 'start-action': 'do_nothing'})
    assert preview.status_code == 200
    assert (b'id="refund-split-toggle"' in preview.content) is shown


@pytest.fixture
def gift_card_payment(paid_order):
    # Half of the order was paid with a gift card, which can be refunded the original way.
    # The only other refund method is "Create a new gift card".
    event = paid_order.event
    event.settings.refund_original_method = True
    event.settings.refund_methods = ['giftcard']
    card = event.organizer.issued_gift_cards.create(secret='SPLITCARD1', currency='USD')
    with scope(event=event, organizer=event.organizer):
        paid_order.total = 20
        paid_order.save(update_fields=['total'])
        payment = paid_order.payments.create(provider='giftcard', amount=10, state='confirmed')
        payment.info_data = {'gift_card': card.pk}
        payment.save()
        yield payment


def refund_preview(client, order, data):
    event = order.event
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{order.code}/refund'
    response = client.post(url, {'start-action': 'do_nothing', **data})
    assert response.status_code == 200
    return response.content.decode()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('already_refunded', [False, True])
def test_fully_refunded_payment_is_not_a_refund_method(
    organizer_client, paid_order, gift_card_payment, already_refunded
):
    if already_refunded:
        paid_order.refunds.create(payment=gift_card_payment, provider='giftcard', amount=10, state='done')
    html = refund_preview(organizer_client, paid_order, {'start-mode': 'full'})
    assert ('id="refund-split-toggle"' in html) is not already_refunded
    # Once nothing is left on the payment, its card cannot be picked either.
    assert (f'name="refund-{gift_card_payment.pk}"' in html) is not already_refunded
    assert ('This payment has already been refunded in full.' in html) is already_refunded


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('refund_total,usable', [('5.00', False), ('10.00', True)])
def test_full_only_payment_is_a_refund_method_only_when_it_fits(
    organizer_client, paid_order, gift_card_payment, refund_total, usable
):
    # A provider that can refund a payment only in full cannot take part in a smaller refund.
    with patch.object(GiftCardPayment, 'payment_partial_refund_supported', return_value=False):
        html = refund_preview(
            organizer_client, paid_order, {'start-mode': 'partial', 'start-partial_amount': refund_total}
        )
    assert ('id="refund-split-toggle"' in html) is usable
    assert (f'name="refund-{gift_card_payment.pk}"' in html) is usable
    assert ('This payment can only be refunded automatically for its full amount.' in html) is not usable
