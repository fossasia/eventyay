from datetime import timedelta

import pytest
from django.test import override_settings
from django.utils.timezone import now
from django_scopes import scope
from rest_framework.exceptions import ValidationError

from eventyay.api.serializers.order import OrderPaymentCreateSerializer
from eventyay.base.models import Order, OrderPayment
from eventyay.config.settings import BaseSettings


@pytest.fixture
def bank_transfer_event(event):
    event.plugins = 'eventyay.plugins.banktransfer'
    event.save(update_fields=['plugins'])
    with scope(event=event, organizer=event.organizer):
        event.settings.payment_banktransfer__enabled = True
        yield event


def test_new_bank_transfer_payments_are_disabled_by_default():
    assert BaseSettings().disable_new_bank_transfer_payments is True


@pytest.mark.django_db
@pytest.mark.parametrize('disabled', [True, False])
def test_bank_transfer_is_only_withheld_from_new_payments(bank_transfer_event, disabled):
    order = Order.objects.create(
        event=bank_transfer_event, status=Order.STATUS_PENDING, total=10,
        datetime=now(), expires=now() + timedelta(days=1),
    )
    payment = order.payments.create(provider='banktransfer', amount=10, state=OrderPayment.PAYMENT_STATE_PENDING)
    with override_settings(DISABLE_NEW_BANK_TRANSFER_PAYMENTS=disabled):
        offered = bank_transfer_event.get_payment_providers(for_new_payment=True)
        assert ('banktransfer' in offered) is not disabled
        assert bank_transfer_event.has_payment_provider is not disabled
        assert payment.payment_provider.identifier == 'banktransfer'


@pytest.mark.django_db
@override_settings(DISABLE_NEW_BANK_TRANSFER_PAYMENTS=True)
def test_api_rejects_new_bank_transfer_payment():
    serializer = OrderPaymentCreateSerializer()
    with pytest.raises(ValidationError, match='unavailable'):
        serializer.validate_provider('banktransfer')
    assert serializer.validate_provider('manual') == 'manual'
