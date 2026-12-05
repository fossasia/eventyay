import pytest
from django.test import override_settings
from django_scopes import scope

from eventyay.base.models import Order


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


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('already_refunded,shown', [(False, True), (True, False)])
def test_fully_refunded_payment_is_not_a_refund_method(organizer_client, paid_order, already_refunded, shown):
    # Half of the order was paid with a gift card, which can be refunded the original way while
    # money is left on that payment. The only other method is "Create a new gift card".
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
        if already_refunded:
            paid_order.refunds.create(payment=payment, provider='giftcard', amount=10, state='done')
    url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/{paid_order.code}/refund'
    preview = organizer_client.post(url, {'start-mode': 'full', 'start-action': 'do_nothing'})
    assert preview.status_code == 200
    assert (b'id="refund-split-toggle"' in preview.content) is shown
