import json
from datetime import timedelta

import pytest
from django.test import override_settings
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.exporters.dekodi import DekodiNREIExporter
from eventyay.base.models import Order, OrderPayment
from eventyay.base.payment import PaymentException
from eventyay.base.plugins import get_all_plugins
from eventyay.base.services.invoices import generate_invoice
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


@pytest.fixture
def pending_order(event):
    with scope(event=event, organizer=event.organizer):
        yield Order.objects.create(
            event=event, code='OPEN', status=Order.STATUS_PENDING, total=10,
            datetime=now(), expires=now() + timedelta(days=1), email='buyer@example.org',
        )


@pytest.mark.django_db
def test_pending_bank_transfer_payment_can_be_given_up(event, pending_order):
    payment = pending_order.payments.create(
        provider='banktransfer', amount=10, state=OrderPayment.PAYMENT_STATE_PENDING
    )
    assert payment.abort_pending_allowed
    payment.cancel()
    payment.refresh_from_db()
    assert payment.state == OrderPayment.PAYMENT_STATE_CANCELED


@pytest.mark.django_db
def test_pending_payment_of_retired_online_provider_is_kept(event, pending_order):
    payment = pending_order.payments.create(provider='paypal', amount=10, state=OrderPayment.PAYMENT_STATE_PENDING)
    assert not payment.abort_pending_allowed
    with pytest.raises(PaymentException):
        payment.cancel()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('provider,allowed', [('banktransfer', True), ('paypal', False)])
def test_buyer_can_change_away_from_pending_bank_transfer(client, event, pending_order, provider, allowed):
    event.plugins = 'eventyay.plugins.manualpayment'
    event.tickets_published = True
    event.save(update_fields=['plugins', 'tickets_published'])
    event.settings.set('payment_manual__enabled', True)
    event.settings.set('require_registered_account_for_tickets', False)
    pending_order.payments.create(provider=provider, amount=10, state=OrderPayment.PAYMENT_STATE_PENDING)
    order_url = f'/{event.organizer.slug}/{event.slug}/order/{pending_order.code}/{pending_order.secret}/'
    response = client.get(f'{order_url}pay/change')
    if allowed:
        assert response.status_code == 200
    else:
        assert response.status_code == 302
        assert response.url.endswith(order_url)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_old_bank_transfer_tab_link_falls_back_to_export(organizer_client, event):
    response = organizer_client.get(
        f'/control/event/{event.organizer.slug}/{event.slug}/orders/import-export/?tab=banktransfer'
    )
    assert response.status_code == 200
    assert response.context['active_tab'] == 'export'


@pytest.mark.django_db
def test_invoice_export_keeps_the_reference_given_to_buyers(event, pending_order):
    event.settings.set('payment_banktransfer_prefix', 'REF')
    event.settings.set('payment_banktransfer_omit_hyphen', True)
    pending_order.payments.create(provider='banktransfer', amount=10, state=OrderPayment.PAYMENT_STATE_PENDING)
    data = DekodiNREIExporter(event)._encode_invoice(generate_invoice(pending_order))
    assert data['PmIs'][0]['PTNo4'] == f'REF {pending_order.full_code}'.replace('-', '')


@pytest.mark.django_db
def test_invoice_export_works_after_shredding_retired_providers(event, pending_order):
    for provider, info in (
        ('paypal', {'id': 'PAY-1', 'payer': {'payer_info': {'email': 'buyer@example.org'}}}),
        ('stripe', {'id': 'ch_1', 'source': {'card': {'last4': '4242'}, 'owner': {'name': 'John Doe'}}}),
    ):
        pending_order.payments.create(
            provider=provider, amount=5, state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            payment_date=now(), info=json.dumps(info),
        )
    invoice = generate_invoice(pending_order)
    PaymentInfoShredder(event).shred_data()
    data = DekodiNREIExporter(event)._encode_invoice(invoice)
    assert len(data['PmIs']) == 2
    assert 'John Doe' not in json.dumps(data['PmIs'])
    assert 'buyer@example.org' not in json.dumps(data['PmIs'])
