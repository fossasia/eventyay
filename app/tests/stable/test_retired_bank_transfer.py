import json
from datetime import timedelta

import pytest
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Order, OrderPayment
from eventyay.base.plugins import get_all_plugins
from eventyay.base.shredder import PaymentInfoShredder


@pytest.fixture
def old_bank_transfer(event):
    event.plugins = 'eventyay.plugins.banktransfer'
    event.save(update_fields=['plugins'])
    with scope(event=event, organizer=event.organizer):
        order = Order.objects.create(
            event=event, status=Order.STATUS_PAID, total=10,
            datetime=now(), expires=now() + timedelta(days=1),
        )
        payment = order.payments.create(
            provider='banktransfer', amount=10, state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            info=json.dumps({'payer': 'John Doe', 'iban': 'DE89370400440532013000'}),
        )
        yield event, payment


@pytest.mark.django_db
def test_bank_transfer_is_gone_even_for_events_that_had_it_enabled(old_bank_transfer):
    event, payment = old_bank_transfer
    assert 'banktransfer' not in event.get_payment_providers()
    assert 'eventyay.plugins.banktransfer' not in {p.module for p in get_all_plugins(include_inactive=True)}
    assert payment.payment_provider is None


@pytest.mark.django_db
def test_old_bank_transfer_details_are_still_shredded(old_bank_transfer):
    event, payment = old_bank_transfer
    PaymentInfoShredder(event).shred_data()
    payment.refresh_from_db()
    assert 'John Doe' not in payment.info
    assert 'DE89370400440532013000' not in payment.info
