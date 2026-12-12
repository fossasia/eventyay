from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from django.apps import apps
from django.db import OperationalError, connections, transaction
from django_scopes import scope

from eventyay.base.models import Order
from eventyay.base.services.orders import OrderChangeManager, cancel_order, cancel_order_positions

pytest_plugins = ("tests.testutils.cancellation_fees",)


@pytest.mark.django_db
@pytest.mark.parametrize('staged', [False, True], ids=['all-at-once', 'partial-then-full'])
def test_cumulative_cancellation_fee(paid_cancellation_order, staged):
    order = paid_cancellation_order
    if staged:
        assert order.user_partial_cancel_fee(Decimal('10.00')) == Decimal('2.00')
        cancel_order_positions(order.pk, [order.positions.first().pk])
        order = Order.objects.get(pk=order.pk)
        assert order.total == Decimal('12.00')
        assert order.user_existing_cancellation_fee == Decimal('2.00')
        assert not order.user_partial_cancel_allowed

    fee = order.user_cancel_fee
    cancel_order(order.pk, cancellation_fee=fee, send_mail=False)
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('4.00')
    assert fee == Decimal('4.00')
    assert order.user_existing_cancellation_fee == Decimal('4.00')
    assert not order.positions.exists()
    assert order.pending_sum == Decimal('-16.00')



@pytest.mark.django_db
def test_cumulative_fee_counts_a_paid_addon_once(cancellation_order_factory):
    order = cancellation_order_factory(prices=('10.00', '5.00', '10.00'))
    ticket, addon, _ = order.positions.order_by('positionid')
    addon.addon_to = ticket
    addon.save(update_fields=['addon_to'])

    cancel_order_positions(order.pk, [ticket.pk, addon.pk])
    order = Order.objects.get(pk=order.pk)
    assert order.user_existing_cancellation_fee == Decimal('2.70')
    assert order.positions.count() == 1

    cancel_order(order.pk, cancellation_fee=order.user_cancel_fee, send_mail=False)
    order.refresh_from_db()
    assert order.total == Decimal('4.50')
    assert order.pending_sum == Decimal('-20.50')


@pytest.mark.django_db(transaction=True, available_apps=[config.name for config in apps.get_app_configs()])
def test_organizer_price_edit_locks_order_before_writing(paid_cancellation_order, monkeypatch):
    order = paid_cancellation_order
    manager = OrderChangeManager(order, None, notify=False)
    manager.change_price(order.positions.first(), Decimal('15.00'))
    perform_operations = manager._perform_operations

    def customer_can_lock_order():
        try:
            with transaction.atomic(), scope(organizer=order.event.organizer, event=order.event):
                Order.objects.select_for_update(nowait=True).get(pk=order.pk)
            return True
        except OperationalError as exc:
            if getattr(exc.__cause__, 'sqlstate', None) != '55P03':
                raise
            return False
        finally:
            connections.close_all()

    def check_lock_before_mutation():
        with ThreadPoolExecutor(max_workers=1) as executor:
            assert executor.submit(customer_can_lock_order).result(timeout=10) is False
        perform_operations()

    monkeypatch.setattr(manager, '_perform_operations', check_lock_before_mutation)
    manager.commit()
    order.refresh_from_db()
    assert order.total == Decimal('25.00')
