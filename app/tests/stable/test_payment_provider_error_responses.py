from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock

import pytest
from django_scopes import scope

from eventyay.api.views.order import PaymentViewSet
from eventyay.base.models import Order, OrderPayment, OrderRefund
from eventyay.base.payment import PaymentException


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('action', 'state', 'message', 'log_prefix'),
    [
        ('refund', OrderPayment.PAYMENT_STATE_CONFIRMED, 'process the refund', 'Payment refund failed'),
        ('cancel', OrderPayment.PAYMENT_STATE_PENDING, 'cancel the payment', 'Payment cancellation failed'),
    ],
)
def test_payment_provider_error_is_handled_without_disclosing_details(
    event, monkeypatch, caplog, action, state, message, log_prefix
):
    provider = Mock()
    provider.execute_refund.side_effect = PaymentException('private provider detail')
    provider.cancel_payment.side_effect = PaymentException('private provider detail')
    monkeypatch.setattr(OrderPayment, 'payment_provider', PropertyMock(return_value=provider))
    monkeypatch.setattr(OrderRefund, 'payment_provider', PropertyMock(return_value=provider))
    monkeypatch.setattr(type(event), 'allows_refund', Mock(return_value=True))
    user = SimpleNamespace(is_authenticated=False)
    request = SimpleNamespace(data={}, auth=None, user=user, event=event)
    view = PaymentViewSet()
    view.request = request

    with scope(event=event, organizer=event.organizer):
        order = Order.objects.create(event=event, status=Order.STATUS_PAID, total=10)
        payment = order.payments.create(provider='manual', amount=10, state=state)
        monkeypatch.setattr(view, 'get_object', lambda: payment)

        response = getattr(view, action)(request)

        if action == 'refund':
            assert order.refunds.get(payment=payment).state == OrderRefund.REFUND_STATE_FAILED
        else:
            payment.refresh_from_db()
            assert payment.state == state

    assert response.status_code == 400
    assert response.data == {'detail': f'The payment provider could not {message}.'}
    assert f'{log_prefix} (payment={payment.pk},' in caplog.text
    assert 'private provider detail' not in caplog.text
