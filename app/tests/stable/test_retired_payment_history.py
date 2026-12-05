from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.test import override_settings
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Order, OrderPayment, OrderRefund
from eventyay.config.settings import DEFAULT_EXCLUDED_PLUGINS, BaseSettings
from eventyay.config.urls import paypal_webhook_compat_paths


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


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_api_cancel_unavailable_payment_is_logged(organizer_client, event):
    with scope(event=event, organizer=event.organizer):
        order = Order.objects.create(
            event=event, code='OPEN', total=10, status=Order.STATUS_PENDING,
            datetime=now(), expires=now() + timedelta(days=1),
        )
        payment = order.payments.create(provider='paypal', amount=10, state=OrderPayment.PAYMENT_STATE_PENDING)
    response = organizer_client.post(
        f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/{order.pk}'
        f'/payments/{payment.local_id}/cancel/'
    )
    assert response.status_code == 400
    with scope(event=event, organizer=event.organizer):
        payment.refresh_from_db()
        assert payment.state == OrderPayment.PAYMENT_STATE_PENDING
        entry = order.all_logentries().get(action_type='eventyay.event.order.payment.canceled.failed')
        assert entry.parsed_data == {'local_id': payment.local_id, 'provider': 'paypal'}


def test_retired_plugins_excluded_by_default_but_opt_in_allowed(monkeypatch):
    assert DEFAULT_EXCLUDED_PLUGINS == ('eventyay_paypal', 'eventyay_bitpay')
    assert BaseSettings().plugins_exclude == DEFAULT_EXCLUDED_PLUGINS
    monkeypatch.setenv('EVY_PLUGINS_EXCLUDE', '[]')
    assert BaseSettings().plugins_exclude == ()


def test_paypal_webhook_aliases_follow_plugin_exclusion():
    fake_views = SimpleNamespace(webhook=lambda request: None)
    with patch('eventyay.config.urls.importlib.import_module', return_value=fake_views) as import_module:
        assert paypal_webhook_compat_paths(DEFAULT_EXCLUDED_PLUGINS) == []
        import_module.assert_not_called()
        paths = paypal_webhook_compat_paths(())
    assert [p.name for p in paths] == [
        'paypal-payment-webhook-compat',
        'paypal-payment-webhook-tickets-compat',
    ]
