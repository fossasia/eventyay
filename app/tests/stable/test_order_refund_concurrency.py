import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal

import pytest
from django.apps import apps
from django.db import DatabaseError, connection, connections, transaction
from django.db.models.query import QuerySet
from django.test import Client, override_settings
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled
from rest_framework.test import APIClient

from eventyay.base.models import (
    Event,
    Order,
    OrderPayment,
    OrderPosition,
    OrderRefund,
    Organizer,
    Product,
    Quota,
    Team,
    TeamAPIToken,
    User,
)
from eventyay.base.payment import BoxOfficeProvider, PaymentException
from eventyay.base.services.locking import LockTimeoutException
from eventyay.base.services.orders import mark_order_refunded
from eventyay.control.views.orders import OrderRefundView


REFUND_URL = '/control/event/dummy/dummy/orders/FOO/refund'


def _get_refund_revision(client, start_data):
    """Fetch the current refund revision from the preview step."""
    preview = client.post(
        REFUND_URL,
        {
            'start-partial_amount': start_data['start-partial_amount'],
            'start-mode': start_data['start-mode'],
            'start-action': start_data['start-action'],
        },
    )
    assert preview.status_code == 200
    return preview.context['refund_revision']


@pytest.fixture
def env():
    with scopes_disabled():
        o = Organizer.objects.create(name='Dummy', slug='dummy')
        event = Event.objects.create(
            organizer=o,
            name='Dummy',
            slug='dummy',
            date_from=now(),
            plugins='',
        )
        user = User.objects.create_user('dummy@dummy.dummy', 'dummy')
        t = Team.objects.create(organizer=o, can_view_orders=True, can_change_orders=True)
        t.members.add(user)
        t.limit_events.add(event)
        order = Order.objects.create(
            code='FOO',
            event=event,
            email='dummy@dummy.test',
            status=Order.STATUS_PENDING,
            datetime=now(),
            expires=now() + timedelta(days=10),
            total=14,
            locale='en',
        )
        source_gc = o.issued_gift_cards.create(
            secret='CONCURRENCY-SRC-1',
            currency=event.currency,
        )
        source_gc.transactions.create(value=Decimal('14.00'))
        order.payments.create(
            amount=order.total,
            provider='giftcard',
            state=OrderPayment.PAYMENT_STATE_PENDING,
            info_data={'gift_card': source_gc.pk},
        )
        ticket = Product.objects.create(
            event=event,
            name='Early-bird ticket',
            category=None,
            default_price=23,
            admission=True,
        )
        event.settings.set('attendee_names_asked', True)
        event.settings.set('locales', ['en', 'de'])
        OrderPosition.objects.create(
            order=order,
            product=ticket,
            variation=None,
            price=Decimal('14'),
            attendee_name_parts={'full_name': 'Peter', '_scheme': 'full'},
        )
        return event, user, order, ticket


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_paid_order_concurrent_recheck_rejects_over_refund(client, env, monkeypatch):
    """
    Test that when a payment row is locked with select_for_update, the view rechecks
    the available refundable balance against the payment's latest state. If another
    transaction reduced available_amount below the requested amount, the over-refund
    is rejected and no additional refund is created.

    A separate confirmed payment is added so the order-wide balance remains sufficient,
    isolating the payment-specific balance check from the order-wide check.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        p = env[2].payments.last()
        p.confirm()
        env[2].payments.create(
            order=env[2],
            amount=Decimal('10.00'),
            provider='manual',
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
        )
    client.login(email='dummy@dummy.dummy', password='dummy')

    post_data = {
        'start-partial_amount': '14.00',
        'start-mode': 'partial',
        'start-action': 'mark_pending',
        f'refund-{p.pk}': '14.00',
        'perform': 'on',
    }
    post_data['refund_revision'] = _get_refund_revision(client, post_data)

    original_select_for_update = QuerySet.select_for_update
    locked_models = []
    simulated = False

    def mock_select_for_update(self, *args, **kwargs):
        """Intercept select_for_update on OrderPayment and simulate concurrent refund."""
        nonlocal simulated
        if self.model in (Order, OrderPayment):
            locked_models.append(self.model)
        if self.model is OrderPayment and not simulated:
            simulated = True
            with scope(event=env[0], organizer=env[0].organizer):
                env[2].refunds.create(
                    order=env[2],
                    payment=p,
                    source=OrderRefund.REFUND_SOURCE_ADMIN,
                    state=OrderRefund.REFUND_STATE_CREATED,
                    amount=Decimal('10.00'),
                    provider=p.provider,
                )
        return original_select_for_update(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, 'select_for_update', mock_select_for_update)

    resp = client.post(
        REFUND_URL,
        post_data,
        follow=True,
    )
    assert OrderPayment in locked_models
    assert b'alert-danger' in resp.content
    assert (
        b'You can not refund more than the amount of a payment that is not yet refunded.'
        in resp.content
    )
    with scope(event=env[0], organizer=env[0].organizer):
        assert list(env[2].refunds.values_list('amount', flat=True)) == [Decimal('10.00')]


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_paid_order_concurrent_payment_locking_success(client, env, monkeypatch):
    """
    Test that when a valid refund is performed under row locks, Order and OrderPayment
    are locked inside an atomic block and execute_refund runs outside the atomic block.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        p = env[2].payments.last()
        p.confirm()
    client.login(email='dummy@dummy.dummy', password='dummy')

    post_data = {
        'start-partial_amount': '14.00',
        'start-mode': 'partial',
        'start-action': 'mark_pending',
        f'refund-{p.pk}': '14.00',
        'perform': 'on',
    }
    post_data['refund_revision'] = _get_refund_revision(client, post_data)

    atomic_active = []
    original_enter = transaction.Atomic.__enter__
    original_exit = transaction.Atomic.__exit__

    def mock_enter(self):
        atomic_active.append(True)
        return original_enter(self)

    def mock_exit(self, *exc):
        if atomic_active:
            atomic_active.pop()
        return original_exit(self, *exc)

    monkeypatch.setattr(transaction.Atomic, '__enter__', mock_enter)
    monkeypatch.setattr(transaction.Atomic, '__exit__', mock_exit)

    executed_outside_atomic = []
    provider_cls = type(p.payment_provider)
    original_execute_refund = provider_cls.execute_refund

    def mock_execute_refund(self, refund):
        executed_outside_atomic.append(len(atomic_active) == 0)
        return original_execute_refund(self, refund)

    monkeypatch.setattr(provider_cls, 'execute_refund', mock_execute_refund)

    original_select_for_update = QuerySet.select_for_update
    locked_models = []

    def mock_select_for_update(self, *args, **kwargs):
        """Intercept select_for_update to track locked models inside atomic transaction."""
        if self.model in (Order, OrderPayment):
            assert len(atomic_active) > 0
            locked_models.append(self.model)
        return original_select_for_update(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, 'select_for_update', mock_select_for_update)

    resp = client.post(
        REFUND_URL,
        post_data,
        follow=True,
    )
    assert Order in locked_models
    assert OrderPayment in locked_models
    assert executed_outside_atomic and all(executed_outside_atomic)
    assert resp.status_code == 200
    with scope(event=env[0], organizer=env[0].organizer):
        assert env[2].refunds.filter(payment=p, amount=Decimal('14.00')).exists()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_paid_order_concurrent_recheck_does_not_leave_giftcard_on_rejection(
    client, env, monkeypatch
):
    """
    Test that when a combined refund (gift card + payment refund) is rejected due to
    concurrent payment balance reduction, no orphan gift card is created on the organizer.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        p = env[2].payments.last()
        p.confirm()
        initial_gc_pks = set(env[0].organizer.issued_gift_cards.values_list('pk', flat=True))
    client.login(email='dummy@dummy.dummy', password='dummy')

    post_data = {
        'start-partial_amount': '14.00',
        'start-mode': 'full',
        'start-action': 'mark_pending',
        'refund-new-giftcard': '4.00',
        f'refund-{p.pk}': '10.00',
        'perform': 'on',
    }
    post_data['refund_revision'] = _get_refund_revision(client, post_data)

    original_select_for_update = QuerySet.select_for_update
    locked_models = []
    simulated = False

    def mock_select_for_update(self, *args, **kwargs):
        """Intercept select_for_update on OrderPayment and simulate concurrent refund."""
        nonlocal simulated
        if self.model in (Order, OrderPayment):
            locked_models.append(self.model)
        if self.model is OrderPayment and not simulated:
            simulated = True
            with scope(event=env[0], organizer=env[0].organizer):
                env[2].refunds.create(
                    order=env[2],
                    payment=p,
                    source=OrderRefund.REFUND_SOURCE_ADMIN,
                    state=OrderRefund.REFUND_STATE_CREATED,
                    amount=Decimal('10.00'),
                    provider=p.provider,
                )
        return original_select_for_update(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, 'select_for_update', mock_select_for_update)

    resp = client.post(
        REFUND_URL,
        post_data,
        follow=True,
    )
    assert OrderPayment in locked_models
    assert b'alert-danger' in resp.content
    assert (
        b'You can not refund more than the amount of a payment that is not yet refunded.'
        in resp.content
    )
    with scope(event=env[0], organizer=env[0].organizer):
        assert env[0].organizer.issued_gift_cards.exclude(pk__in=initial_gc_pks).count() == 0
        assert list(env[2].refunds.values_list('amount', flat=True)) == [Decimal('10.00')]


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_paid_order_concurrent_recheck_giftcard_created_on_success(client, env, monkeypatch):
    """
    Test that when a combined refund request (gift card and payment refund) passes locked
    validation, the gift card is created within the transaction, saved with the refund,
    and verified to have a linked transaction.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        p = env[2].payments.last()
        p.confirm()
        initial_gc_pks = set(env[0].organizer.issued_gift_cards.values_list('pk', flat=True))
    client.login(email='dummy@dummy.dummy', password='dummy')

    post_data = {
        'start-partial_amount': '14.00',
        'start-mode': 'full',
        'start-action': 'mark_pending',
        'refund-new-giftcard': '4.00',
        f'refund-{p.pk}': '10.00',
        'perform': 'on',
    }
    post_data['refund_revision'] = _get_refund_revision(client, post_data)

    atomic_active = []
    original_enter = transaction.Atomic.__enter__
    original_exit = transaction.Atomic.__exit__

    def mock_enter(self):
        atomic_active.append(True)
        return original_enter(self)

    def mock_exit(self, *exc):
        if atomic_active:
            atomic_active.pop()
        return original_exit(self, *exc)

    monkeypatch.setattr(transaction.Atomic, '__enter__', mock_enter)
    monkeypatch.setattr(transaction.Atomic, '__exit__', mock_exit)

    executed_outside_atomic = []
    provider_cls = type(p.payment_provider)
    original_execute_refund = provider_cls.execute_refund

    def mock_execute_refund(self, refund):
        if refund.payment_id is not None:
            executed_outside_atomic.append(len(atomic_active) == 0)
        return original_execute_refund(self, refund)

    monkeypatch.setattr(provider_cls, 'execute_refund', mock_execute_refund)

    original_select_for_update = QuerySet.select_for_update
    locked_models = []

    def mock_select_for_update(self, *args, **kwargs):
        """Intercept select_for_update to track locked models inside atomic transaction."""
        if self.model in (Order, OrderPayment):
            assert len(atomic_active) > 0
            locked_models.append(self.model)
        return original_select_for_update(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, 'select_for_update', mock_select_for_update)

    resp = client.post(
        REFUND_URL,
        post_data,
        follow=True,
    )
    assert Order in locked_models
    assert OrderPayment in locked_models
    assert executed_outside_atomic and all(executed_outside_atomic)
    assert resp.status_code == 200
    with scope(event=env[0], organizer=env[0].organizer):
        new_cards = env[0].organizer.issued_gift_cards.exclude(pk__in=initial_gc_pks)
        assert new_cards.count() == 1
        card = new_cards.first()
        refund_amounts = sorted(env[2].refunds.values_list('amount', flat=True))
        assert refund_amounts == [Decimal('4.00'), Decimal('10.00')]
        gc_refund = env[2].refunds.get(provider='giftcard', payment__isnull=True)
        assert gc_refund.state == OrderRefund.REFUND_STATE_DONE
        assert gc_refund.amount == Decimal('4.00')
        assert gc_refund.info_data.get('gift_card') == card.pk
        assert card.transactions.filter(refund=gc_refund, value=Decimal('4.00')).exists()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_paid_order_external_refund_deducted_from_order_wide_balance(client, env, monkeypatch):
    """
    Test that concurrent external refunds in REFUND_STATE_EXTERNAL are deducted from order-wide
    available funds during choose_form lock validation, preventing paymentless refunds from
    over-refunding.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        p = env[2].payments.last()
        p.confirm()
    client.login(email='dummy@dummy.dummy', password='dummy')

    post_data = {
        'start-partial_amount': '14.00',
        'start-mode': 'partial',
        'start-action': 'mark_pending',
        'refund-manual': '14.00',
        'manual_state': 'done',
        'perform': 'on',
    }
    post_data['refund_revision'] = _get_refund_revision(client, post_data)

    original_select_for_update = QuerySet.select_for_update
    locked_models = []
    simulated = False

    def mock_select_for_update(self, *args, **kwargs):
        """Intercept select_for_update on Order and simulate concurrent external refund."""
        nonlocal simulated
        if self.model in (Order, OrderPayment):
            locked_models.append(self.model)
        if self.model is Order and not simulated:
            simulated = True
            with scope(event=env[0], organizer=env[0].organizer):
                env[2].refunds.create(
                    order=env[2],
                    payment=p,
                    source=OrderRefund.REFUND_SOURCE_EXTERNAL,
                    state=OrderRefund.REFUND_STATE_EXTERNAL,
                    amount=Decimal('4.00'),
                    provider=p.provider,
                )
        return original_select_for_update(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, 'select_for_update', mock_select_for_update)

    resp = client.post(
        REFUND_URL,
        post_data,
        follow=True,
    )
    assert Order in locked_models
    assert b'alert-danger' in resp.content
    assert (
        b'You can not refund more than the amount of a payment that is not yet refunded.'
        in resp.content
    )
    with scope(event=env[0], organizer=env[0].organizer):
        assert list(env[2].refunds.values_list('amount', flat=True)) == [Decimal('4.00')]


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_paid_order_existing_external_refund_rejected_by_form_validation(client, env):
    """
    Test that when an external refund already exists on an order, OrderRefundForm rejects
    any partial_amount exceeding Order.payment_refund_sum at form validation.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        p = env[2].payments.last()
        p.confirm()
        env[2].refunds.create(
            order=env[2],
            payment=p,
            source=OrderRefund.REFUND_SOURCE_EXTERNAL,
            state=OrderRefund.REFUND_STATE_EXTERNAL,
            amount=Decimal('4.00'),
            provider=p.provider,
        )
    client.login(email='dummy@dummy.dummy', password='dummy')

    resp = client.post(
        REFUND_URL,
        {
            'start-partial_amount': '14.00',
            'start-mode': 'partial',
            'start-action': 'mark_pending',
        },
        follow=True,
    )
    assert 'form' in resp.context
    assert 'partial_amount' in resp.context['form'].errors
    assert b'The refund amount needs to be positive and no more than 10.00.' in resp.content
    with scope(event=env[0], organizer=env[0].organizer):
        assert list(env[2].refunds.values_list('amount', flat=True)) == [Decimal('4.00')]


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('amount', ['10.00', '14.00'])
def test_full_refund_respects_external_credit(client, env, amount):
    event, _, order, _ = env
    with scope(event=event, organizer=event.organizer):
        p = order.payments.last()
        p.confirm()
        p.create_external_refund(amount=Decimal('4.00'))
    client.login(email='dummy@dummy.dummy', password='dummy')

    post_data = {
        'start-partial_amount': amount,
        'start-mode': 'full',
        'start-action': 'mark_pending',
        f'refund-{p.pk}': amount,
        'perform': 'on',
    }
    post_data['refund_revision'] = _get_refund_revision(client, post_data)

    resp = client.post(
        REFUND_URL,
        post_data,
        follow=True,
    )
    assert resp.status_code == 200
    with scope(event=event, organizer=event.organizer):
        assert order.refunds.get(state=OrderRefund.REFUND_STATE_EXTERNAL).amount == Decimal('4.00')
        if amount == '14.00':
            assert order.refunds.count() == 1
            assert order.available_refund_balance == Decimal('10.00')
        else:
            assert order.refunds.get(state=OrderRefund.REFUND_STATE_DONE).amount == Decimal('10.00')
            assert order.available_refund_balance == Decimal('0.00')


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_paid_order_concurrent_paymentless_refund_rejects_over_refund(
    client, env, monkeypatch
):
    """
    Test that paymentless refunds serialize under order lock and recheck order-wide
    refundable balance. If another transaction reduced order balance below requested
    amount, the excess paymentless refund is rejected.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        p = env[2].payments.last()
        p.confirm()
    client.login(email='dummy@dummy.dummy', password='dummy')

    post_data = {
        'start-partial_amount': '14.00',
        'start-mode': 'partial',
        'start-action': 'mark_pending',
        'refund-manual': '14.00',
        'manual_state': 'done',
        'perform': 'on',
    }
    post_data['refund_revision'] = _get_refund_revision(client, post_data)

    original_select_for_update = QuerySet.select_for_update
    locked_models = []
    simulated = False

    def mock_select_for_update(self, *args, **kwargs):
        """Intercept select_for_update on Order and simulate concurrent paymentless refund."""
        nonlocal simulated
        if self.model in (Order, OrderPayment):
            locked_models.append(self.model)
        if self.model is Order and not simulated:
            simulated = True
            with scope(event=env[0], organizer=env[0].organizer):
                env[2].refunds.create(
                    order=env[2],
                    payment=None,
                    source=OrderRefund.REFUND_SOURCE_ADMIN,
                    state=OrderRefund.REFUND_STATE_DONE,
                    amount=Decimal('10.00'),
                    provider='manual',
                )
        return original_select_for_update(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, 'select_for_update', mock_select_for_update)

    resp = client.post(
        REFUND_URL,
        post_data,
        follow=True,
    )
    assert Order in locked_models
    assert b'alert-danger' in resp.content
    assert (
        b'You can not refund more than the amount of a payment that is not yet refunded.'
        in resp.content
    )
    with scope(event=env[0], organizer=env[0].organizer):
        assert list(env[2].refunds.values_list('amount', flat=True)) == [Decimal('10.00')]


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_paid_order_concurrent_unconfirmed_payment_rejects_refund(client, env, monkeypatch):
    """
    Test that if a payment transitions to a non-confirmed state (e.g. CANCELED) before
    lock acquisition, the view rejects the refund under lock and displays the standard error.

    A separate confirmed payment is added so the order-wide balance remains sufficient,
    isolating the payment state check from the order-wide balance check.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        p = env[2].payments.last()
        p.confirm()
        env[2].payments.create(
            order=env[2],
            amount=Decimal('14.00'),
            provider='manual',
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
        )
    client.login(email='dummy@dummy.dummy', password='dummy')

    post_data = {
        'start-partial_amount': '14.00',
        'start-mode': 'partial',
        'start-action': 'mark_pending',
        f'refund-{p.pk}': '14.00',
        'perform': 'on',
    }
    post_data['refund_revision'] = _get_refund_revision(client, post_data)

    original_select_for_update = QuerySet.select_for_update
    locked_models = []
    simulated = False

    def mock_select_for_update(self, *args, **kwargs):
        """Intercept select_for_update on OrderPayment and change state to CANCELED."""
        nonlocal simulated
        if self.model in (Order, OrderPayment):
            locked_models.append(self.model)
        if self.model is OrderPayment and not simulated:
            simulated = True
            with scope(event=env[0], organizer=env[0].organizer):
                p.state = OrderPayment.PAYMENT_STATE_CANCELED
                p.save(update_fields=['state'])
        return original_select_for_update(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, 'select_for_update', mock_select_for_update)

    resp = client.post(
        REFUND_URL,
        post_data,
        follow=True,
    )
    assert OrderPayment in locked_models
    assert b'alert-danger' in resp.content
    assert (
        b'You can not refund more than the amount of a payment that is not yet refunded.'
        in resp.content
    )
    with scope(event=env[0], organizer=env[0].organizer):
        assert env[2].refunds.count() == 0


@pytest.mark.django_db
def test_create_external_refund_completes_when_pending_sum_reaches_zero(env):
    """
    Test that OrderPayment.create_external_refund leaves partial refunds in
    REFUND_STATE_EXTERNAL without altering Order.pending_sum, and transitions
    to REFUND_STATE_DONE when pending_sum + r.amount reaches zero.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        order = env[2]
        order.total = Decimal('10.00')
        order.save(update_fields=['total'])
        p = order.payments.last()
        p.confirm()
        assert order.pending_sum == Decimal('-4.00')

        partial_ext = p.create_external_refund(amount=Decimal('2.00'))
        partial_ext.refresh_from_db()
        assert partial_ext.state == OrderRefund.REFUND_STATE_EXTERNAL
        assert order.pending_sum == Decimal('-4.00')
        assert order.available_refund_balance == Decimal('12.00')

        second_order = Order.objects.create(
            code='FOO-EXACT',
            event=env[0],
            email='dummy@dummy.test',
            status=Order.STATUS_PAID,
            datetime=now(),
            expires=now() + timedelta(days=10),
            total=Decimal('10.00'),
            locale='en',
        )
        p2 = second_order.payments.create(
            amount=Decimal('14.00'),
            provider='manual',
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
        )
        assert second_order.pending_sum == Decimal('-4.00')

        exact_ext = p2.create_external_refund(amount=Decimal('4.00'))
        exact_ext.refresh_from_db()
        assert exact_ext.state == OrderRefund.REFUND_STATE_DONE
        assert second_order.pending_sum == Decimal('0.00')
        assert second_order.available_refund_balance == Decimal('10.00')


@pytest.mark.django_db
def test_paid_order_external_refund_keeps_pending_sum_and_not_underpaid(env):
    """
    Test that an unacknowledged REFUND_STATE_EXTERNAL refund keeps Order.pending_sum at 0.00
    and Order.annotate_overpayments is_underpaid=False while reducing available_refund_balance.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        order = env[2]
        p = order.payments.last()
        p.confirm()
        order.refunds.create(
            amount=Decimal('10.00'),
            state=OrderRefund.REFUND_STATE_EXTERNAL,
            source=OrderRefund.REFUND_SOURCE_EXTERNAL,
            provider='manual',
        )
        assert order.pending_sum == Decimal('0.00')
        assert order.payment_refund_sum == Decimal('14.00')
        assert order.available_refund_balance == Decimal('4.00')
        annotated = Order.annotate_overpayments(Order.objects.filter(pk=order.pk)).first()
        assert not annotated.is_underpaid
        assert not annotated.is_overpaid
        assert not annotated.has_pending_refund
        assert annotated.has_external_refund


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_process_external_refund_get_does_not_double_count_pending_sum(client, env):
    """
    Test that OrderRefundProcess.get() shows pending_sum + refund.amount without
    double-counting REFUND_STATE_EXTERNAL and does not pre-select cancellation for partials.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        order = env[2]
        order.total = Decimal('100.00')
        order.status = Order.STATUS_PAID
        order.save(update_fields=['total', 'status'])
        p = order.payments.last()
        p.amount = Decimal('100.00')
        p.state = OrderPayment.PAYMENT_STATE_CONFIRMED
        p.save(update_fields=['amount', 'state'])
        ext_refund = order.refunds.create(
            amount=Decimal('50.00'),
            state=OrderRefund.REFUND_STATE_EXTERNAL,
            source=OrderRefund.REFUND_SOURCE_EXTERNAL,
            provider='manual',
            payment=p,
        )
    client.login(email='dummy@dummy.dummy', password='dummy')

    resp = client.get(f'/control/event/dummy/dummy/orders/FOO/refunds/{ext_refund.pk}/process')
    assert resp.status_code == 200
    assert resp.context['pending_sum'] == Decimal('50.00')
    assert resp.context['propose_cancel'] is False


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_amount_does_not_match_or_invalid(client, env):
    with scope(event=env[0], organizer=env[0].organizer):
        p = env[2].payments.last()
        p.confirm()
    client.login(email='dummy@dummy.dummy', password='dummy')
    revision = _get_refund_revision(
        client,
        {
            'start-partial_amount': '7.00',
            'start-mode': 'partial',
            'start-action': 'mark_pending',
        },
    )
    resp = client.post(
        REFUND_URL,
        {
            'start-partial_amount': '7.00',
            'start-mode': 'partial',
            'start-action': 'mark_pending',
            'refund-manual': '4.00',
            f'refund-{p.pk}': '4.00',
            'manual_state': 'pending',
            'refund_revision': revision,
            'perform': 'on',
        },
        follow=True,
    )
    assert b'alert-danger' in resp.content
    assert b'do not match the' in resp.content
    resp = client.post(
        REFUND_URL,
        {
            'start-partial_amount': '15.00',
            'start-mode': 'partial',
            'start-action': 'mark_pending',
            'refund-manual': '0.00',
            f'refund-{p.pk}': '15.00',
            'manual_state': 'pending',
            'refund_revision': revision,
            'perform': 'on',
        },
        follow=True,
    )
    assert b'alert-danger' in resp.content
    assert b'The refund amount needs to be positive' in resp.content
    resp = client.post(
        REFUND_URL,
        {
            'start-partial_amount': '7.00',
            'start-mode': 'partial',
            'start-action': 'mark_pending',
            'refund-manual': '-3.00',
            f'refund-{p.pk}': '10.00',
            'manual_state': 'pending',
            'refund_revision': revision,
            'perform': 'on',
        },
        follow=True,
    )
    assert b'alert-danger' in resp.content
    assert b'invalid number' in resp.content
    resp = client.post(
        REFUND_URL,
        {
            'start-partial_amount': '7.00',
            'start-mode': 'partial',
            'start-action': 'mark_pending',
            'refund-manual': 'AA',
            f'refund-{p.pk}': '10.00',
            'manual_state': 'pending',
            'refund_revision': revision,
            'perform': 'on',
        },
        follow=True,
    )
    assert b'alert-danger' in resp.content
    assert b'invalid number' in resp.content


def post_in_worker(client, url, data=None, *, follow=False):
    try:
        return client.post(url, data, follow=follow)
    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True, available_apps=[app.name for app in apps.get_app_configs()])
@pytest.mark.usefixtures('disable_cache_writes')
@pytest.mark.skipif(connection.vendor != 'postgresql', reason='Requires PostgreSQL row-lock contention.')
@override_settings(SITE_URL='https://testserver')
def test_real_two_connection_concurrent_refund_serializes_without_over_refund(env, monkeypatch):
    """
    Test real PostgreSQL row-level lock contention across two concurrent HTTP clients/connections
    without mocking QuerySet.select_for_update, verifying only one full refund succeeds.
    """

    with scope(event=env[0], organizer=env[0].organizer):
        p = env[2].payments.last()
        p.confirm()
        team = env[1].teams.first()
        user2 = User.objects.create_user('dummy2@dummy.dummy', 'dummy')
        team.members.add(user2)

    client1 = Client()
    assert client1.login(email='dummy@dummy.dummy', password='dummy')
    client2 = Client()
    assert client2.login(email='dummy2@dummy.dummy', password='dummy')

    post_data = {
        'start-partial_amount': '14.00',
        'start-mode': 'partial',
        'start-action': 'mark_pending',
        f'refund-{p.pk}': '14.00',
        'perform': 'on',
    }
    post_data['refund_revision'] = _get_refund_revision(client1, post_data)

    barrier = threading.Barrier(2, timeout=10)
    original_refund_revision = OrderRefundView._refund_revision

    def synced_refund_revision(self):
        rev = original_refund_revision(self)
        if 'perform' in self.request.POST:
            barrier.wait()
        return rev

    monkeypatch.setattr(OrderRefundView, '_refund_revision', synced_refund_revision)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(post_in_worker, client, REFUND_URL, dict(post_data)) for client in (client1, client2)
        ]
        responses = [future.result(timeout=15) for future in futures]

    assert sorted(response.status_code for response in responses) == [200, 302]
    failed = next(response for response in responses if response.status_code == 200)
    assert b'alert-danger' in failed.content

    with scope(event=env[0], organizer=env[0].organizer):
        refunds = list(env[2].refunds.values_list('amount', flat=True))
        assert refunds == [Decimal('14.00')]


@pytest.mark.django_db
def test_api_payment_refund_locks_order_and_respects_external_refund(
    env, allow_all_entitlements, monkeypatch
):
    """
    Test that OrderPaymentViewSet.refund locks Order -> OrderPayment and deducts
    REFUND_STATE_EXTERNAL refunds from available balance.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        event = env[0]
        order = env[2]
        p = order.payments.last()
        p.confirm()
        order.refunds.create(
            amount=Decimal('4.00'),
            state=OrderRefund.REFUND_STATE_EXTERNAL,
            source=OrderRefund.REFUND_SOURCE_EXTERNAL,
            provider='manual',
        )
        token = TeamAPIToken.objects.create(team=env[1].teams.first(), name='Refund API Test')

    api_client = APIClient()
    api_client.credentials(HTTP_AUTHORIZATION=f'Token {token.token}')
    url = (
        f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/{order.pk}/'
        f'payments/{p.local_id}/refund/'
    )

    locked_models = []
    original_select_for_update = QuerySet.select_for_update

    def track_select_for_update(self, *args, **kwargs):
        if self.model in (Order, OrderPayment):
            locked_models.append(self.model)
        return original_select_for_update(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, 'select_for_update', track_select_for_update)

    resp = api_client.post(url, {'amount': '14.00'}, format='json')
    assert resp.status_code == 400
    assert 'only 10.00 are available to refund' in str(resp.data)
    assert locked_models[:2] == [Order, OrderPayment]


@pytest.mark.django_db
def test_api_refund_create_locks_order(env, allow_all_entitlements, monkeypatch):
    """
    Test that OrderRefundViewSet.create acquires an Order row lock under transaction.atomic.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        event = env[0]
        order = env[2]
        p = order.payments.last()
        p.confirm()
        token = TeamAPIToken.objects.create(team=env[1].teams.first(), name='Refund Create Test')

    api_client = APIClient()
    api_client.credentials(HTTP_AUTHORIZATION=f'Token {token.token}')
    url = f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/{order.pk}/refunds/'

    locked_models = []
    original_select_for_update = QuerySet.select_for_update

    def track_select_for_update(self, *args, **kwargs):
        if self.model in (Order, OrderPayment):
            locked_models.append(self.model)
        return original_select_for_update(self, *args, **kwargs)

    monkeypatch.setattr(QuerySet, 'select_for_update', track_select_for_update)

    resp = api_client.post(
        url,
        {
            'state': OrderRefund.REFUND_STATE_CREATED,
            'provider': 'manual',
            'amount': '5.00',
            'source': OrderRefund.REFUND_SOURCE_ADMIN,
        },
        format='json',
    )
    assert resp.status_code == 201
    assert Order in locked_models


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('audit_fails', [False, True])
def test_refund_paid_order_unexpected_exception_keeps_refund_reserved(client, env, monkeypatch, caplog, audit_fails):
    """
    Test that an unexpected non-PaymentException error during execute_refund leaves the
    refund in REFUND_STATE_CREATED (preserving balance reservation), does not mark the
    order refunded, and does not expose raw exception text to the user.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        p = env[2].payments.last()
        p.confirm()
    client.login(email='dummy@dummy.dummy', password='dummy')

    post_data = {
        'start-partial_amount': '14.00',
        'start-mode': 'partial',
        'start-action': 'mark_refunded',
        f'refund-{p.pk}': '14.00',
        'perform': 'on',
    }
    post_data['refund_revision'] = _get_refund_revision(client, post_data)

    provider_cls = type(p.payment_provider)

    def mock_execute_refund(self, refund):
        raise TimeoutError('internal gateway secret traceback')

    monkeypatch.setattr(provider_cls, 'execute_refund', mock_execute_refund)

    if audit_fails:
        original_log_action = Order.log_action

        def fail_refund_audit(self, action, *args, **kwargs):
            if action == 'eventyay.event.order.refund.failed':
                raise DatabaseError('internal audit details')
            return original_log_action(self, action, *args, **kwargs)

        monkeypatch.setattr(Order, 'log_action', fail_refund_audit)

    resp = client.post(
        REFUND_URL,
        post_data,
        follow=True,
    )
    assert resp.status_code == 200
    assert b'alert-danger' in resp.content
    assert b'status could not be confirmed' in resp.content
    assert b'internal gateway secret traceback' not in resp.content
    assert 'internal gateway secret traceback' not in caplog.text
    assert 'internal audit details' not in caplog.text
    if audit_fails:
        assert 'DatabaseError' in caplog.text
    with scope(event=env[0], organizer=env[0].organizer):
        env[2].refresh_from_db()
        assert env[2].status == Order.STATUS_PAID
        refund = env[2].refunds.get(payment=p)
        assert refund.state == OrderRefund.REFUND_STATE_CREATED
        assert refund.amount == Decimal('14.00')


@pytest.mark.django_db
@pytest.mark.parametrize('external, partial, remaining', [('14', True, '0'), ('20', True, '0'), ('4', False, '10')])
@pytest.mark.parametrize('currency_precision', [False, True])
def test_proposal_skips_unavailable_payments(env, monkeypatch, external, partial, remaining, currency_precision):
    event, _, order, _ = env
    with scope(event=event, organizer=event.organizer):
        payment = order.payments.get()
        payment.confirm()
        payment.create_external_refund(amount=Decimal(external))
        if not partial:
            monkeypatch.setattr(payment.payment_provider, 'payment_partial_refund_supported', lambda payment: False)

        proposals = order.propose_auto_refunds(Decimal('10.00'), [payment], currency_precision=currency_precision)
        assert proposals == {}
        assert payment.available_amount == Decimal(remaining)


@pytest.mark.django_db
def test_external_refund_with_uncached_order(env):
    event, _, order, _ = env
    with scope(event=event, organizer=event.organizer):
        payment = OrderPayment.objects.get(order=order)
        payment.confirm()
        payment = OrderPayment.objects.get(pk=payment.pk)
    refund = payment.create_external_refund(amount=Decimal('4.00'))
    assert refund.order_id == order.pk


@pytest.fixture
def disable_cache_writes(monkeypatch):
    monkeypatch.setattr('eventyay.base.models.cache.VersionedModel._set_cache_version_sync', lambda self: None)


def run_on_other_connection(event, action):
    def run():
        try:
            if connection.vendor == 'postgresql':
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '5s'")
            with scope(event=event, organizer=event.organizer):
                action()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(run).result(timeout=15)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_rejected_new_giftcard_drops_rolled_back_card_reference(client, env, monkeypatch):
    event, user, order, _ = env
    with scope(event=event, organizer=event.organizer):
        payment = order.payments.get()
        payment.confirm()
        cards = event.organizer.issued_gift_cards.count()
    client.force_login(user)

    def reject(self, refund):
        assert refund.info_data['gift_card']
        raise PaymentException('Card rejected')

    monkeypatch.setattr(type(payment.payment_provider), 'execute_refund', reject)
    data = {
        'start-partial_amount': '14.00',
        'start-mode': 'partial',
        'start-action': 'mark_pending',
        'refund-new-giftcard': '14.00',
        'perform': 'on',
    }
    data['refund_revision'] = _get_refund_revision(client, data)
    assert client.post(REFUND_URL, data).status_code == 302

    with scope(event=event, organizer=event.organizer):
        refund = order.refunds.get()
        assert refund.state == OrderRefund.REFUND_STATE_FAILED
        assert refund.info_data == {OrderRefund.GIFT_CARD_PROVIDER_MANAGED: True}
        assert event.organizer.issued_gift_cards.count() == cards
        assert order.available_refund_balance == payment.amount


@pytest.mark.django_db(transaction=True, available_apps=[app.name for app in apps.get_app_configs()])
@pytest.mark.usefixtures('disable_cache_writes')
@pytest.mark.parametrize('action', ['done', 'cancel'])
@pytest.mark.parametrize('raises', [True, False])
@override_settings(SITE_URL='https://testserver')
def test_provider_failure_preserves_concurrent_refund_action(client, env, monkeypatch, action, raises):
    event, user, order, _ = env
    with scope(event=event, organizer=event.organizer):
        payment = order.payments.get()
        payment.provider = 'boxoffice'
        payment.info = '{}'
        payment.save(update_fields=['provider', 'info'])
        payment.confirm()
    client.force_login(user)
    organizer = Client()
    organizer.force_login(user)

    def reject_after_manual_action(self, refund):
        assert refund.can_mark_done_manually()
        url = f'/control/event/dummy/dummy/orders/FOO/refunds/{refund.pk}/{action}'
        run_on_other_connection(event, lambda: organizer.post(url))
        if raises:
            raise PaymentException('Provider rejected the refund')
        refund.state = OrderRefund.REFUND_STATE_FAILED

    monkeypatch.setattr(BoxOfficeProvider, 'payment_refund_supported', lambda self, payment: True)
    monkeypatch.setattr(BoxOfficeProvider, 'execute_refund', reject_after_manual_action)
    data = {
        'start-partial_amount': '14.00',
        'start-mode': 'partial',
        'start-action': 'mark_pending',
        f'refund-{payment.pk}': '14.00',
        'perform': 'on',
    }
    data['refund_revision'] = _get_refund_revision(client, data)
    response = client.post(REFUND_URL, data, follow=True)

    with scope(event=event, organizer=event.organizer):
        refund = order.refunds.get()
        if action == 'done':
            assert refund.state == OrderRefund.REFUND_STATE_DONE
            assert refund.execution_date is not None
            assert order.available_refund_balance == 0
        else:
            assert refund.state == OrderRefund.REFUND_STATE_CANCELED
            assert order.available_refund_balance == payment.amount
        assert not order.all_logentries().filter(action_type='eventyay.event.order.refund.failed').exists()
    assert b'The refund history changed' in response.content
    assert b'Provider rejected the refund' not in response.content


@pytest.mark.django_db(transaction=True, available_apps=[app.name for app in apps.get_app_configs()])
@pytest.mark.usefixtures('disable_cache_writes')
@override_settings(SITE_URL='https://testserver')
def test_mark_pending_preserves_cancellation_during_refund(client, env, offsetting_refund, monkeypatch):
    event, _, order, _ = env
    destination, data = offsetting_refund
    provider = type(event.get_payment_providers()['offsetting'])
    execute = provider.execute_refund

    def cancel_during_refund(self, refund):
        run_on_other_connection(event, lambda: mark_order_refunded(order))
        return execute(self, refund)

    monkeypatch.setattr(provider, 'execute_refund', cancel_during_refund)
    data['refund_revision'] = _get_refund_revision(client, data)
    assert client.post(REFUND_URL, data).status_code == 302

    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
        assert order.status == Order.STATUS_CANCELED
        assert order.cancellation_date is not None
        assert destination.payments.get().state == OrderPayment.PAYMENT_STATE_CONFIRMED


@pytest.mark.django_db(transaction=True, available_apps=[app.name for app in apps.get_app_configs()])
@pytest.mark.usefixtures('disable_cache_writes')
@pytest.mark.parametrize('complete_second', [False, True])
@override_settings(SITE_URL='https://testserver')
def test_refund_paid_order_split_refund_unhandled_error_records_outcomes_and_cancels_unattempted(
    client, env, monkeypatch, complete_second
):
    """
    A provider error leaves the uncertain refund reserved. Cleanup cancels only
    unattempted refunds still in CREATED and preserves concurrent completions.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        order = env[2]
        p1 = order.payments.last()
        p1.amount = Decimal('10.00')
        p1.save(update_fields=['amount'])
        gc2 = env[0].organizer.issued_gift_cards.create(
            secret='CONCURRENCY-SRC-2',
            currency=env[0].currency,
        )
        gc2.transactions.create(value=Decimal('4.00'))
        p2 = order.payments.create(
            amount=Decimal('4.00'),
            provider='giftcard',
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            info_data={'gift_card': gc2.pk},
        )
        p1.confirm()
    client.login(email='dummy@dummy.dummy', password='dummy')

    post_data = {
        'start-partial_amount': '14.00',
        'start-mode': 'full',
        'start-action': 'mark_pending',
        'refund-new-giftcard': '2.00',
        f'refund-{p1.pk}': '8.00',
        f'refund-{p2.pk}': '4.00',
        'perform': 'on',
    }
    post_data['refund_revision'] = _get_refund_revision(client, post_data)

    provider_cls = type(p1.payment_provider)
    original_execute_refund = provider_cls.execute_refund

    def complete_reserved_refund():
        reserved = order.refunds.get(payment=p2)
        original_execute_refund(reserved.payment_provider, reserved)

    def mock_execute_refund(self, refund):
        if refund.payment_id == p1.pk:
            if complete_second:
                run_on_other_connection(env[0], complete_reserved_refund)
            raise KeyError('unexpected provider bug')
        return original_execute_refund(self, refund)

    monkeypatch.setattr(provider_cls, 'execute_refund', mock_execute_refund)

    with pytest.raises(KeyError):
        client.post(REFUND_URL, post_data)

    with scope(event=env[0], organizer=env[0].organizer):
        r_gc = order.refunds.get(payment__isnull=True)
        r_p1 = order.refunds.get(payment=p1)
        r_p2 = order.refunds.get(payment=p2)
        assert r_gc.state == OrderRefund.REFUND_STATE_DONE
        assert r_p1.state == OrderRefund.REFUND_STATE_CREATED
        expected = OrderRefund.REFUND_STATE_DONE if complete_second else OrderRefund.REFUND_STATE_CANCELED
        assert r_p2.state == expected
        assert order.all_logentries().filter(action_type='eventyay.event.order.refund.failed').exists()
        canceled = order.all_logentries().filter(action_type='eventyay.event.order.refund.canceled')
        assert canceled.exists() == (not complete_second)
        assert order.all_logentries().filter(action_type='eventyay.event.order.refund.note').exists()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_order_revalidates_preview_revision_under_lock(
    env, client, monkeypatch
):
    """
    Revalidate refund_revision against locked_order before saving reservations so a concurrent
    partial refund that still leaves enough balance cannot slip past the pre-lock check.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        order = env[2]
        p = order.payments.create(
            amount=Decimal('14.00'),
            provider='manual',
            state=OrderPayment.PAYMENT_STATE_PENDING,
        )
        p.confirm()
    client.login(email='dummy@dummy.dummy', password='dummy')

    post_data = {
        'start-partial_amount': '5.00',
        'start-mode': 'partial',
        'start-action': 'do_nothing',
        'refund-manual': '5.00',
        'perform': 'on',
    }
    post_data['refund_revision'] = _get_refund_revision(client, post_data)

    injected = {'done': False}
    original_select_for_update = QuerySet.select_for_update

    def inject_concurrent_partial_refund(self, *args, **kwargs):
        qs = original_select_for_update(self, *args, **kwargs)
        if self.model is Order and not injected['done']:
            injected['done'] = True
            with scope(event=env[0], organizer=env[0].organizer):
                order.refunds.create(
                    payment=p,
                    amount=Decimal('5.00'),
                    provider='manual',
                    state=OrderRefund.REFUND_STATE_DONE,
                    source=OrderRefund.REFUND_SOURCE_ADMIN,
                )
        return qs

    monkeypatch.setattr(QuerySet, 'select_for_update', inject_concurrent_partial_refund)

    resp = client.post(REFUND_URL, post_data, follow=True)
    assert injected['done'] is True
    assert b'The refund history changed. Review the current balance before continuing.' in resp.content

    with scope(event=env[0], organizer=env[0].organizer):
        assert list(order.refunds.values_list('amount', flat=True)) == [Decimal('5.00')]


@pytest.mark.django_db
@pytest.mark.parametrize('second_state', [OrderRefund.REFUND_STATE_CANCELED, OrderRefund.REFUND_STATE_FAILED])
def test_overlapping_partial_refunds_release_unused_balance(env, second_state):
    event, _, order, _ = env
    with scope(event=event, organizer=event.organizer):
        payment = order.payments.get()
        payment.confirm()
        half = Decimal('7.00')
        reservation = {
            'payment': payment,
            'amount': half,
            'provider': payment.provider,
            'state': OrderRefund.REFUND_STATE_CREATED,
            'source': OrderRefund.REFUND_SOURCE_ADMIN,
        }
        first = order.refunds.create(**reservation)
        second = order.refunds.create(**reservation)
        first.done()
        assert order.available_refund_balance == 0
        assert order.propose_auto_refunds(half) == {}

        second.state = second_state
        second.save(update_fields=['state'])
        payment.refresh_from_db()
        assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
        assert order.available_refund_balance == half
        assert order.propose_auto_refunds(half) == {payment: half}

        order.refunds.create(**reservation).done()
        payment.refresh_from_db()
        assert payment.state == OrderPayment.PAYMENT_STATE_REFUNDED


@pytest.mark.django_db
def test_api_manual_offsetting_refund_can_be_completed(env, allow_all_entitlements):
    event, user, order, _ = env
    with scope(event=event, organizer=event.organizer):
        order.payments.get().confirm()
        token = TeamAPIToken.objects.create(team=user.teams.first(), name='Record offsetting refund')

    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f'Token {token.token}')
    url = f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/{order.pk}/refunds/'
    response = client.post(
        url,
        {
            'provider': 'offsetting',
            'source': OrderRefund.REFUND_SOURCE_ADMIN,
            'state': OrderRefund.REFUND_STATE_CREATED,
            'amount': '5.00',
            'info': {'orders': ['DEST2']},
        },
        format='json',
    )
    assert response.status_code == 201
    with scope(event=event, organizer=event.organizer):
        refund = order.refunds.get()
    assert client.post(f'{url}{refund.local_id}/done/').status_code == 200
    with scope(event=event, organizer=event.organizer):
        refund.refresh_from_db()
        assert refund.state == OrderRefund.REFUND_STATE_DONE
        assert refund.execution_date is not None


@pytest.mark.django_db
def test_unacknowledged_external_refund_reduces_availability_without_marking_payment_refunded(env):
    """
    Unacknowledged EXTERNAL refunds reduce refundable availability without prematurely
    transitioning OrderPayment.state to PAYMENT_STATE_REFUNDED in OrderRefund.done().
    """
    with scope(event=env[0], organizer=env[0].organizer):
        order = env[2]
        p = order.payments.create(
            amount=Decimal('14.00'),
            provider='manual',
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
        )
        p.confirm()
        r_ext = order.refunds.create(
            payment=p,
            amount=Decimal('6.00'),
            provider='manual',
            state=OrderRefund.REFUND_STATE_EXTERNAL,
            source=OrderRefund.REFUND_SOURCE_EXTERNAL,
        )

        assert p.refunded_amount == Decimal('0.00')
        assert p.refunded_amount_including_external == Decimal('6.00')

        r_normal = order.refunds.create(
            payment=p,
            amount=Decimal('8.00'),
            provider='manual',
            state=OrderRefund.REFUND_STATE_CREATED,
            source=OrderRefund.REFUND_SOURCE_ADMIN,
        )
        r_normal.done()
        p.refresh_from_db()
        assert p.state == OrderPayment.PAYMENT_STATE_CONFIRMED
        assert p.refunded_amount == Decimal('8.00')
        assert p.refunded_amount_including_external == Decimal('14.00')

        r_ext.done()
        p.refresh_from_db()
        assert p.state == OrderPayment.PAYMENT_STATE_REFUNDED
        assert p.refunded_amount == Decimal('14.00')


@pytest.mark.django_db(transaction=True, available_apps=[app.name for app in apps.get_app_configs()])
@pytest.mark.usefixtures('disable_cache_writes')
@pytest.mark.skipif(connection.vendor != 'postgresql', reason='Requires PostgreSQL row-lock contention.')
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('mode', ['original_giftcard', 'new_giftcard'])
def test_real_two_connection_giftcard_reservation_blocks_manual_done_until_credit(
    env, monkeypatch, mode
):
    """
    Two-connection regression: pause after committing a gift-card refund reservation (both
    original gift-card payment and new gift-card issuance) before provider execution, attempt
    manual completion via OrderRefundDone from a second request/connection, and assert no
    refund or payment state changes occur until GiftCardPayment.execute_refund() credits the card.
    """

    with scope(event=env[0], organizer=env[0].organizer):
        event = env[0]
        order = env[2]
        p = order.payments.last()
        p.confirm()
        team = env[1].teams.first()
        user2 = User.objects.create_user('dummy2@dummy.dummy', 'dummy')
        team.members.add(user2)

    client1 = Client()
    assert client1.login(email='dummy@dummy.dummy', password='dummy')
    client2 = Client()
    assert client2.login(email='dummy2@dummy.dummy', password='dummy')

    if mode == 'original_giftcard':
        post_data = {
            'start-partial_amount': '14.00',
            'start-mode': 'partial',
            'start-action': 'mark_pending',
            f'refund-{p.pk}': '14.00',
            'perform': 'on',
        }
    else:
        post_data = {
            'start-partial_amount': '14.00',
            'start-mode': 'partial',
            'start-action': 'mark_pending',
            'refund-new-giftcard': '14.00',
            'perform': 'on',
        }
    post_data['refund_revision'] = _get_refund_revision(client1, post_data)

    provider_paused = threading.Event()
    allow_provider_continue = threading.Event()
    original_log_action = Order.log_action

    def pause_before_provider_execution(self, action, *args, **kwargs):
        res = original_log_action(self, action, *args, **kwargs)
        if action == 'eventyay.event.order.refund.created':
            provider_paused.set()
            assert allow_provider_continue.wait(timeout=15)
        return res

    monkeypatch.setattr(Order, 'log_action', pause_before_provider_execution)

    with ThreadPoolExecutor(max_workers=2) as executor:
        refund_request = executor.submit(post_in_worker, client1, REFUND_URL, post_data)
        try:
            assert provider_paused.wait(timeout=15)

            with scope(event=event, organizer=event.organizer):
                pending_refund = order.refunds.get()
                assert pending_refund.state == OrderRefund.REFUND_STATE_CREATED
                assert pending_refund.info_data.get(OrderRefund.GIFT_CARD_PROVIDER_MANAGED) is True
                assert pending_refund.can_mark_done_manually() is False

            done_url = (
                f'/control/event/{event.organizer.slug}/{event.slug}'
                f'/orders/{order.code}/refunds/{pending_refund.pk}/done'
            )
            manual_request = executor.submit(post_in_worker, client2, done_url, follow=True)
            response = manual_request.result(timeout=15)
            assert b'This refund can not be processed at the moment.' in response.content

            # Before provider execution resumes, neither refund nor payment state may have changed.
            with scope(event=event, organizer=event.organizer):
                pending_refund.refresh_from_db()
                p.refresh_from_db()
                assert pending_refund.state == OrderRefund.REFUND_STATE_CREATED
                assert pending_refund.has_gift_card_credit() is False
                assert p.state == OrderPayment.PAYMENT_STATE_CONFIRMED
        finally:
            allow_provider_continue.set()
            refund_response = refund_request.result(timeout=15)

    assert refund_response.status_code == 302

    # Once provider execution finishes, the credit exists and the refund is DONE.
    with scope(event=event, organizer=event.organizer):
        pending_refund.refresh_from_db()
        p.refresh_from_db()
        assert pending_refund.state == OrderRefund.REFUND_STATE_DONE
        assert pending_refund.has_gift_card_credit() is True
        if mode == 'original_giftcard':
            assert p.state == OrderPayment.PAYMENT_STATE_REFUNDED
        else:
            assert p.state == OrderPayment.PAYMENT_STATE_CONFIRMED
            assert event.organizer.issued_gift_cards.filter(
                pk=pending_refund.info_data['gift_card']
            ).exists()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_paid_order_split_giftcard_and_offsetting_aborted_loop_cancels_unattempted_transfer(
    client, env, monkeypatch
):
    """
    When a split refund combines a new gift card with an offsetting transfer to another order
    and the gift-card provider aborts the loop with an unexpected exception, the unattempted
    transfer must be canceled (not left DONE), the source order's remaining refundable balance
    must not be reduced by the unattempted transfer, and the destination order must have no
    payments.
    """
    with scope(event=env[0], organizer=env[0].organizer):
        event = env[0]
        order = env[2]
        p = order.payments.last()
        p.confirm()
        dest_order = Order.objects.create(
            code='DEST1',
            event=event,
            email='dest@dummy.test',
            status=Order.STATUS_PENDING,
            datetime=now(),
            expires=now() + timedelta(days=10),
            total=Decimal('10.00'),
            locale='en',
        )
    client.login(email='dummy@dummy.dummy', password='dummy')

    post_data = {
        'start-partial_amount': '14.00',
        'start-mode': 'full',
        'start-action': 'mark_pending',
        'refund-new-giftcard': '4.00',
        'refund-offsetting': '10.00',
        'order-offsetting': 'DEST1',
        'perform': 'on',
    }
    post_data['refund_revision'] = _get_refund_revision(client, post_data)

    provider_cls = type(p.payment_provider)

    def raise_unexpected_error(self, refund):
        raise KeyError('unexpected provider bug')

    monkeypatch.setattr(provider_cls, 'execute_refund', raise_unexpected_error)

    with pytest.raises(KeyError):
        client.post(REFUND_URL, post_data)

    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
        dest_order.refresh_from_db()
        r_gc = order.refunds.get(provider='giftcard')
        r_offset = order.refunds.get(provider='offsetting')
        assert r_gc.state == OrderRefund.REFUND_STATE_CREATED
        assert r_offset.state == OrderRefund.REFUND_STATE_CANCELED
        assert order.payment_refund_sum == Decimal('10.00')
        assert dest_order.payments.count() == 0
        assert dest_order.status == Order.STATUS_PENDING


@pytest.fixture
def offsetting_refund(client, env):
    event, _, order, _ = env
    with scope(event=event, organizer=event.organizer):
        order.payments.last().confirm()
        dest_order = Order.objects.create(
            code='DEST2',
            event=event,
            email='dest2@dummy.test',
            status=Order.STATUS_PENDING,
            datetime=now(),
            expires=now() + timedelta(days=10),
            total=Decimal('5.00'),
            locale='en',
        )
    client.login(email='dummy@dummy.dummy', password='dummy')

    post_data = {
        'start-partial_amount': '5.00',
        'start-mode': 'partial',
        'start-action': 'mark_pending',
        'refund-offsetting': '5.00',
        'order-offsetting': 'DEST2',
        'perform': 'on',
    }
    return dest_order, post_data


@pytest.mark.django_db
@pytest.mark.parametrize('reason', ['approval_required', 'quota_exhausted', 'lock_timeout'])
@override_settings(SITE_URL='https://testserver')
def test_offsetting_rejection_releases_source_balance(client, env, offsetting_refund, reason, monkeypatch):
    event, _, order, ticket = env
    destination, data = offsetting_refund
    with scope(event=event, organizer=event.organizer):
        if reason == 'approval_required':
            destination.require_approval = True
            destination.save(update_fields=['require_approval'])
        elif reason == 'lock_timeout':
            destination.expires = now() + timedelta(minutes=5)
            destination.save(update_fields=['expires'])

            def busy_event(*args, **kwargs):
                raise LockTimeoutException()

            monkeypatch.setattr('eventyay.base.services.locking.lock_event', busy_event)
        else:
            destination.status = Order.STATUS_EXPIRED
            destination.save(update_fields=['status'])
            destination.positions.create(product=ticket, price=destination.total)
            quota = Quota.objects.create(event=event, name='Sold out', size=0)
            quota.products.add(ticket)

    data['refund_revision'] = _get_refund_revision(client, data)
    response = client.post(REFUND_URL, data, follow=True)
    assert response.status_code == 200
    assert b'One of the refunds failed to be processed' in response.content

    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
        refund = order.refunds.get(provider='offsetting')
        assert refund.state == OrderRefund.REFUND_STATE_FAILED
        assert refund.execution_date is None
        assert order.status == Order.STATUS_PAID
        assert order.available_refund_balance == Decimal('14.00')
        assert not destination.payments.exists()
        assert Order.objects.get(pk=destination.pk).status == destination.status


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_paid_order_offsetting_reserved_then_completed_with_destination_credit(
    client, env, offsetting_refund, monkeypatch
):
    event, _, order, _ = env
    dest_order, post_data = offsetting_refund
    post_data['refund_revision'] = _get_refund_revision(client, post_data)

    observed_pre_execution = []
    offsetting_cls = type(event.get_payment_providers()['offsetting'])
    original_execute = offsetting_cls.execute_refund

    def spy_execute_refund(self, refund):
        refund.refresh_from_db()
        observed_pre_execution.append((refund.state, refund.can_mark_done_manually()))
        return original_execute(self, refund)

    monkeypatch.setattr(offsetting_cls, 'execute_refund', spy_execute_refund)

    resp = client.post(REFUND_URL, post_data, follow=True)
    assert resp.status_code == 200
    assert observed_pre_execution == [(OrderRefund.REFUND_STATE_CREATED, False)]

    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
        dest_order.refresh_from_db()
        r_offset = order.refunds.get(provider='offsetting')
        assert r_offset.state == OrderRefund.REFUND_STATE_DONE
        assert r_offset.execution_date is not None
        assert order.payment_refund_sum == Decimal('9.00')
        dest_payment = dest_order.payments.get()
        assert dest_payment.provider == 'offsetting'
        assert dest_payment.amount == Decimal('5.00')
        assert dest_payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
        assert dest_order.status == Order.STATUS_PAID
