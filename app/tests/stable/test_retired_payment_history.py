from datetime import timedelta

import pytest
from django.test import override_settings
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Order, OrderPayment, OrderRefund


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('provider', ['paypal', 'bitpay'])
def test_retired_provider_history(organizer_client, event, provider):
    with scope(event=event, organizer=event.organizer):
        assert provider not in event.get_payment_providers()
        order = Order.objects.create(
            event=event, code='HISTORY', total=10, status=Order.STATUS_PAID,
            datetime=now(), expires=now() + timedelta(days=1), email='buyer@example.org',
        )
        payment = order.payments.create(provider=provider, amount=10, state=OrderPayment.PAYMENT_STATE_CONFIRMED)
        order.refunds.create(payment=payment, provider=provider, amount=3, state=OrderRefund.REFUND_STATE_DONE,
                             source=OrderRefund.REFUND_SOURCE_ADMIN)
    response = organizer_client.get(f'/control/event/{event.organizer.slug}/{event.slug}/orders/{order.code}/')
    assert response.status_code == 200
    assert response.content.count(provider.encode()) >= 2


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('state', ['created', 'pending'])
def test_cancel_unavailable_payment_preserves_history(organizer_client, event, state):
    with scope(event=event, organizer=event.organizer):
        order = Order.objects.create(
            event=event, code='OPEN', total=10, status=Order.STATUS_PENDING,
            datetime=now(), expires=now() + timedelta(days=1),
        )
        payment = order.payments.create(provider='paypal', amount=10, state=state)
        response = organizer_client.post(
            f'/control/event/{event.organizer.slug}/{event.slug}/orders/{order.code}/payments/{payment.pk}/cancel'
        )
        assert response.status_code == 302
        payment.refresh_from_db()
        assert payment.state == state
        assert order.all_logentries().filter(action_type='eventyay.event.order.payment.canceled.failed').exists()
