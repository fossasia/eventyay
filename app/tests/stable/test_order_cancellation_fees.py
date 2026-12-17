import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal

import pytest
from django.apps import apps
from django.db import OperationalError, connection, connections, transaction
from django.utils.timezone import now
from django_scopes import get_scope, scope, scopes_disabled

from eventyay.base.models import Order
from eventyay.base.models.orders import OrderFee, OrderPayment
from eventyay.base.services.anonymize import anonymize_order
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


@pytest.mark.django_db
@pytest.mark.parametrize('staged', [False, True], ids=['all-at-once', 'partial-then-full'])
@pytest.mark.parametrize('percentage,fixed', [('10.00', '0.00'), ('0.00', '2.00')], ids=['percentage', 'fixed'])
def test_cumulative_cancellation_fee_single_component(cancellation_order_factory, staged, percentage, fixed):
    order = cancellation_order_factory(percentage=percentage, fixed=fixed)
    if staged:
        assert order.user_partial_cancel_fee(Decimal('10.00')) == Decimal('1.00')
        cancel_order_positions(order.pk, [order.positions.first().pk])
        order = Order.objects.get(pk=order.pk)
        assert order.total == Decimal('11.00')

    fee = order.user_cancel_fee
    cancel_order(order.pk, cancellation_fee=fee, send_mail=False)
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('2.00')
    assert fee == Decimal('2.00')
    assert order.user_existing_cancellation_fee == Decimal('2.00')
    assert order.pending_sum == Decimal('-18.00')


@pytest.mark.django_db
def test_cumulative_cancellation_fee_with_accounted_refund(paid_cancellation_order):
    order = paid_cancellation_order
    cancel_order_positions(order.pk, [order.positions.first().pk])
    order = Order.objects.get(pk=order.pk)
    order.payments.get().create_external_refund(amount=Decimal('8.00'))
    assert order.payment_refund_sum == Decimal('12.00')
    assert order.pending_sum == Decimal('0.00')

    cancel_order(order.pk, cancellation_fee=order.user_cancel_fee, send_mail=False)
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('4.00')
    assert order.pending_sum == Decimal('-8.00')
    assert order.refunds.get().amount == Decimal('8.00')


@pytest.mark.django_db
@pytest.mark.parametrize('prices,percentage,fixed,partial_fees,final_fee', [
    (('10.00', '10.00', '10.00', '10.00'), '10.00', '4.00', ('2.00', '2.00', '2.00'), '8.00'),
    (('5.00', '10.00', '15.00'), '10.00', '3.00', ('1.00', '2.00'), '6.00'),
    (('0.01', '0.04', '0.95'), '10.00', '0.00', ('0.00', '0.01'), '0.10'),
    (('0.01', '0.01', '0.01', '0.02'), '0.00', '0.03', ('0.01', '0.00', '0.01'), '0.03'),
], ids=['mixed-repeated', 'unequal-prices', 'percentage-rounding', 'fixed-rounding'])
def test_cumulative_cancellation_fee_repeated_partials(
    cancellation_order_factory, prices, percentage, fixed, partial_fees, final_fee
):
    order = cancellation_order_factory(prices=prices, percentage=percentage, fixed=fixed)
    assert order.user_cancel_fee == Decimal(final_fee)
    charged = Decimal('0.00')
    for expected_fee in partial_fees:
        position = order.positions.order_by('positionid').first()
        estimate = order.user_partial_cancel_fee(position.price)
        cancel_order_positions(order.pk, [position.pk])
        order = Order.objects.get(pk=order.pk)
        charged += Decimal(expected_fee)
        assert estimate == Decimal(expected_fee)
        assert order.user_existing_cancellation_fee == charged

    assert not order.user_partial_cancel_allowed
    cancel_order(order.pk, cancellation_fee=order.user_cancel_fee, send_mail=False)
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal(final_fee)
    assert order.user_existing_cancellation_fee == Decimal(final_fee)


@pytest.mark.django_db
@pytest.mark.parametrize('staged', [False, True], ids=['all-at-once', 'partial-then-full'])
def test_cumulative_cancellation_fee_retains_extra_fees(cancellation_order_factory, staged):
    order = cancellation_order_factory(extra_fees=(
        (OrderFee.FEE_TYPE_PAYMENT, '3.00'),
        (OrderFee.FEE_TYPE_SHIPPING, '2.00'),
        (OrderFee.FEE_TYPE_SERVICE, '1.00'),
    ))
    order.event.settings.cancel_allow_user_paid_keep_fees = True
    order.fees.create(fee_type=OrderFee.FEE_TYPE_SHIPPING, value=Decimal('100.00'), canceled=True)
    assert order.user_cancel_fee == Decimal('10.00')
    if staged:
        assert order.user_partial_cancel_fee(Decimal('10.00')) == Decimal('4.08')
        cancel_order_positions(order.pk, [order.positions.first().pk])
        order = Order.objects.get(pk=order.pk)
        assert order.total == Decimal('20.08')
        assert order.user_existing_cancellation_fee == Decimal('4.08')

    fee = order.user_cancel_fee
    cancel_order(order.pk, cancellation_fee=fee, send_mail=False)
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('10.00')
    assert fee == Decimal('10.00')
    assert order.pending_sum == Decimal('-16.00')


@pytest.mark.django_db
@pytest.mark.parametrize('keep_fees,expected_fee,expected_balance', [
    (False, '7.30', '-40.70'),
    (True, '9.10', '-38.90'),
])
def test_cumulative_cancellation_fee_existing_full_fee_control(
    cancellation_order_factory, keep_fees, expected_fee, expected_balance
):
    order = cancellation_order_factory(
        prices=('23.00', '23.00'),
        fixed='2.50',
        extra_fees=((OrderFee.FEE_TYPE_SHIPPING, '2.00'),),
    )
    order.event.settings.cancel_allow_user_paid_keep_fees = keep_fees
    assert order.user_cancel_fee == Decimal(expected_fee)
    cancel_order(order.pk, cancellation_fee=order.user_cancel_fee, send_mail=False)
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal(expected_fee)
    assert order.pending_sum == Decimal(expected_balance)


@pytest.mark.django_db
def test_cumulative_cancellation_fee_partial_cap(cancellation_order_factory):
    order = cancellation_order_factory(percentage='250.00', fixed='100.00')
    assert order.user_partial_cancel_fee(Decimal('10.00')) == Decimal('10.00')
    cancel_order_positions(order.pk, [order.positions.first().pk])
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('20.00')
    assert order.user_existing_cancellation_fee == Decimal('10.00')
    assert order.pending_sum == Decimal('0.00')


@pytest.mark.django_db
def test_cumulative_cancellation_fee_after_organizer_replacement(paid_cancellation_order):
    order = paid_cancellation_order
    original = order.positions.first()
    manager = OrderChangeManager(order, None, notify=False)
    manager.cancel(original)
    manager.add_position(original.product, None, price=Decimal('10.00'))
    manager.commit()
    order = Order.objects.get(pk=order.pk)
    assert order.all_positions.count() == 3
    assert order.positions.count() == 2
    assert order.total == Decimal('20.00')
    assert order.user_cancel_fee == Decimal('4.00')
    assert order.user_partial_cancel_fee(Decimal('10.00')) == Decimal('2.00')

    cancel_order_positions(order.pk, [order.positions.first().pk])
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('12.00')
    cancel_order(order.pk, cancellation_fee=order.user_cancel_fee, send_mail=False)
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('4.00')
    assert order.pending_sum == Decimal('-16.00')


@pytest.mark.django_db
def test_cumulative_cancellation_fee_after_reinstatement(paid_cancellation_order):
    order = paid_cancellation_order
    position = order.positions.first()
    cancel_order_positions(order.pk, [position.pk])
    order = Order.objects.get(pk=order.pk)
    position = order.all_positions.get(pk=position.pk)
    manager = OrderChangeManager(order, None, notify=False)
    manager.reinstate(position)
    manager.cancel_fee(order.fees.get(fee_type=OrderFee.FEE_TYPE_CANCELLATION))
    manager.commit()
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('20.00')
    assert order.positions.count() == 2
    assert order.user_existing_cancellation_fee == Decimal('0.00')
    assert order.user_cancel_fee == Decimal('4.00')
    assert order.user_partial_cancel_fee(Decimal('10.00')) == Decimal('2.00')

    cancel_order_positions(order.pk, [position.pk])
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('12.00')
    cancel_order(order.pk, cancellation_fee=order.user_cancel_fee, send_mail=False)
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('4.00')
    assert order.user_existing_cancellation_fee == Decimal('4.00')
    assert order.pending_sum == Decimal('-16.00')


@pytest.mark.django_db
def test_cumulative_cancellation_fee_legacy_control(paid_cancellation_order):
    order = paid_cancellation_order
    manager = OrderChangeManager(order, None, notify=False)
    manager.cancel(order.positions.first())
    manager.add_fee(OrderFee(order=order, fee_type=OrderFee.FEE_TYPE_CANCELLATION, value=Decimal('2.00')))
    manager.commit()
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('12.00')
    assert order.user_existing_cancellation_fee == Decimal('2.00')
    assert order.user_cancel_fee == Decimal('3.20')

    cancel_order(order.pk, cancellation_fee=order.user_cancel_fee, send_mail=False)
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('3.20')
    assert order.pending_sum == Decimal('-16.80')


@pytest.mark.django_db
def test_cumulative_cancellation_fee_preserves_metadata(paid_cancellation_order):
    order = paid_cancellation_order
    position = order.positions.first()
    metadata = {'external_reference': {'id': 'external-17', 'flags': ['keep']}}
    order.meta_info = json.dumps(metadata)
    order.save(update_fields=['meta_info'])
    position.meta_info = json.dumps(metadata)
    position.save(update_fields=['meta_info'])

    cancel_order_positions(order.pk, [position.pk])
    order = Order.objects.get(pk=order.pk)
    position = order.all_positions.get(pk=position.pk)
    assert order.meta_info_data['external_reference'] == metadata['external_reference']
    assert position.meta_info_data['external_reference'] == metadata['external_reference']

    cancel_order(order.pk, cancellation_fee=order.user_cancel_fee, send_mail=False)
    order = Order.objects.get(pk=order.pk)
    position = order.all_positions.get(pk=position.pk)
    assert order.meta_info_data['external_reference'] == metadata['external_reference']
    assert position.meta_info_data['external_reference'] == metadata['external_reference']


@pytest.mark.django_db
@pytest.mark.parametrize('mutation,expected_total,expected_fee', [
    ('percentage', '12.00', '4.40'),
    ('changed-fee', '13.00', '3.30'),
    ('added-fee', '13.00', '3.30'),
    ('ticket-price', '7.00', '2.70'),
])
def test_cancellation_followup_changed_state_fallback(
    paid_cancellation_order, mutation, expected_total, expected_fee
):
    order = paid_cancellation_order
    assert order.total == Decimal('20.00')
    assert order.user_partial_cancel_fee(Decimal('10.00')) == Decimal('2.00')
    cancel_order_positions(order.pk, [order.positions.first().pk])
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('12.00')
    assert order.user_existing_cancellation_fee == Decimal('2.00')

    if mutation == 'percentage':
        order.event.settings.cancel_allow_user_paid_keep_percentage = Decimal('20.00')
    else:
        manager = OrderChangeManager(order, None, notify=False)
        if mutation == 'changed-fee':
            manager.change_fee(order.fees.get(), Decimal('3.00'))
        elif mutation == 'added-fee':
            manager.add_fee(OrderFee(order=order, fee_type=OrderFee.FEE_TYPE_CANCELLATION, value=Decimal('1.00')))
        else:
            manager.change_price(order.positions.get(), Decimal('5.00'))
        manager.commit()
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal(expected_total)
    assert order.user_cancel_fee == Decimal(expected_fee)

    cancel_order(order.pk, cancellation_fee=order.user_cancel_fee, send_mail=False)
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal(expected_fee)
    assert order.user_existing_cancellation_fee == Decimal(expected_fee)
    assert order.pending_sum == Decimal(expected_fee) - Decimal('20.00')


@pytest.mark.django_db
@pytest.mark.parametrize('recancel', [False, True], ids=['incomplete-group', 'organizer-recancel'])
def test_cancellation_followup_incomplete_group_fallback(cancellation_order_factory, recancel):
    order = cancellation_order_factory(prices=('10.00', '10.00', '10.00'), fixed='3.00')
    positions = list(order.positions.order_by('positionid'))
    assert order.total == Decimal('30.00')
    assert order.user_partial_cancel_fee(Decimal('20.00')) == Decimal('4.00')
    cancel_order_positions(order.pk, [position.pk for position in positions[:2]])
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('14.00')
    assert order.user_existing_cancellation_fee == Decimal('4.00')

    manager = OrderChangeManager(order, None, notify=False)
    manager.reinstate(order.all_positions.get(pk=positions[0].pk))
    manager.commit()
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('24.00')
    assert order.positions.count() == 2
    assert order.user_existing_cancellation_fee == Decimal('4.00')

    if recancel:
        manager = OrderChangeManager(order, None, notify=False)
        manager.cancel(order.positions.get(pk=positions[0].pk))
        manager.commit()
        order = Order.objects.get(pk=order.pk)
        assert order.total == Decimal('14.00')
        assert order.positions.count() == 1
        expected_fee = Decimal('4.40')
    else:
        expected_fee = Decimal('5.40')
    assert order.user_existing_cancellation_fee == Decimal('4.00')
    assert order.user_cancel_fee == expected_fee
    cancel_order(order.pk, cancellation_fee=order.user_cancel_fee, send_mail=False)
    order = Order.objects.get(pk=order.pk)
    assert order.total == expected_fee
    assert order.pending_sum == expected_fee - Decimal('30.00')


@pytest.mark.django_db
def test_cancellation_followup_split_liability_fallback(cancellation_order_factory):
    order = cancellation_order_factory(prices=('10.00', '10.00', '10.00', '10.00'), fixed='4.00')
    metadata = {'external_reference': {'id': 'split-17', 'flags': ['keep']}}
    order.meta_info = json.dumps(metadata)
    order.save(update_fields=['meta_info'])
    assert order.total == Decimal('40.00')
    positions = list(order.positions.order_by('positionid'))
    assert order.user_partial_cancel_fee(Decimal('20.00')) == Decimal('4.00')
    cancel_order_positions(order.pk, [position.pk for position in positions[:2]])
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('24.00')
    assert order.user_existing_cancellation_fee == Decimal('4.00')

    manager = OrderChangeManager(order, None, notify=False)
    manager.split(order.positions.order_by('positionid').first())
    manager.commit()
    order = Order.objects.get(pk=order.pk)
    split_order = Order.objects.get(pk=manager.split_order.pk)
    assert order.total == split_order.total == Decimal('14.00')
    assert order.positions.count() == split_order.positions.count() == 1
    assert order.all_positions.filter(canceled=True).count() == 2
    assert not split_order.all_positions.filter(canceled=True).exists()
    assert order.user_existing_cancellation_fee == split_order.user_existing_cancellation_fee == Decimal('4.00')
    assert order.fees.get().pk != split_order.fees.get().pk
    assert order.payment_refund_sum == Decimal('26.00')
    assert split_order.payment_refund_sum == Decimal('14.00')
    assert order.refunds.get(provider='offsetting').amount == Decimal('14.00')
    assert split_order.payments.get(provider='offsetting').amount == Decimal('14.00')
    assert order.meta_info_data['external_reference'] == metadata['external_reference']
    assert split_order.meta_info_data['external_reference'] == metadata['external_reference']

    assert order.user_cancel_fee == split_order.user_cancel_fee == Decimal('5.40')


@pytest.mark.django_db
@pytest.mark.parametrize('raw_metadata', [
    '{broken', '[{"external_reference": "keep"}]',
], ids=['invalid-json', 'array'])
def test_cancellation_followup_malformed_metadata_fallback(paid_cancellation_order, raw_metadata):
    order = paid_cancellation_order
    for position in order.positions.all():
        position.meta_info = raw_metadata
        position.save(update_fields=['meta_info'])
    assert order.total == Decimal('20.00')
    assert order.user_cancel_fee == Decimal('4.00')
    assert order.user_partial_cancel_fee(Decimal('10.00')) == Decimal('2.00')
    cancel_order_positions(order.pk, [order.positions.first().pk])
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('12.00')
    assert order.user_existing_cancellation_fee == Decimal('2.00')
    assert all(position.meta_info == raw_metadata for position in order.all_positions.all())
    assert order.user_cancel_fee == Decimal('3.20')

    cancel_order(order.pk, cancellation_fee=order.user_cancel_fee, send_mail=False)
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('3.20')
    assert order.pending_sum == Decimal('-16.80')
    assert all(position.meta_info == raw_metadata for position in order.all_positions.all())


@pytest.fixture
def cancellation_review_order_factory(event, cancellation_order_factory, monkeypatch):
    event.settings.invoice_generate = 'False'
    monkeypatch.setattr('eventyay.base.services.orders.notify_user_changed_order', lambda *args, **kwargs: None)
    return cancellation_order_factory


@pytest.mark.django_db
@pytest.mark.parametrize('operation', ['cancel', 'reinstate'])
@pytest.mark.parametrize('customer_canceled', [False, True], ids=['unmarked', 'customer-marked'])
def test_cancellation_review_stale_position_after_anonymization(
    cancellation_review_order_factory, operation, customer_canceled
):
    order = cancellation_review_order_factory()
    position = order.positions.first()
    metadata = {
        'attendee_form_data': {'name': 'Alex'},
        'external_reference': {'id': 'ticket-17', 'flags': ['keep']},
    }
    position.meta_info = json.dumps(metadata)
    position.save(update_fields=['meta_info'])
    if customer_canceled:
        cancel_order_positions(order.pk, [position.pk])
    elif operation == 'reinstate':
        manager = OrderChangeManager(order, None, notify=False)
        manager.cancel(position)
        manager.commit()
    order = Order.objects.get(pk=order.pk)
    stale_position = order.all_positions.get(pk=position.pk)
    if customer_canceled and operation == 'cancel':
        manager = OrderChangeManager(order, None, notify=False)
        manager.reinstate(order.all_positions.get(pk=position.pk))
        manager.commit()

    order.event.date_from = now() - timedelta(days=2)
    order.event.date_to = now() - timedelta(days=1)
    order.event.save(update_fields=['date_from', 'date_to'])
    anonymize_order(order)
    assert 'attendee_form_data' not in order.all_positions.get(pk=position.pk).meta_info_data
    assert stale_position.meta_info_data['attendee_form_data'] == {'name': 'Alex'}

    order.refresh_from_db()
    manager = OrderChangeManager(order, None, notify=False)
    if operation == 'cancel':
        manager.cancel(stale_position)
    else:
        manager.reinstate(stale_position)
    manager.commit()
    position = order.all_positions.get(pk=position.pk)
    assert position.canceled is (operation == 'cancel')
    assert position.meta_info_data['external_reference'] == metadata['external_reference']
    assert 'attendee_form_data' not in position.meta_info_data


@pytest.mark.django_db
def test_cancellation_review_unpaid_partial_then_payment(cancellation_review_order_factory):
    order = cancellation_review_order_factory()
    order.event.settings.cancel_allow_user = True
    order.status = Order.STATUS_PENDING
    order.expires = now() + timedelta(days=2)
    order.save(update_fields=['status', 'expires'])
    payment = order.payments.get()
    payment.state = OrderPayment.PAYMENT_STATE_CREATED
    payment.save(update_fields=['state'])
    assert order.total == Decimal('20.00')
    assert order.pending_sum == Decimal('20.00')
    assert order.user_partial_cancel_fee(Decimal('10.00')) == Decimal('0.00')
    assert not order.refunds.exists()

    cancel_order_positions(order.pk, [order.positions.first().pk])
    order = Order.objects.get(pk=order.pk)
    assert order.status == Order.STATUS_PENDING
    assert order.total == Decimal('10.00')
    assert order.pending_sum == Decimal('10.00')
    assert not order.fees.exists()
    assert not order.refunds.exists()
    payment.refresh_from_db()
    payment.amount = Decimal('10.00')
    payment.save(update_fields=['amount'])
    payment.confirm(send_mail=False)
    order = Order.objects.get(pk=order.pk)
    assert order.status == Order.STATUS_PAID
    assert order.payment_refund_sum == Decimal('10.00')
    assert order.pending_sum == Decimal('0.00')
    assert not order.refunds.exists()

    fee = order.user_cancel_fee
    cancel_order(order.pk, cancellation_fee=fee, send_mail=False)
    order = Order.objects.get(pk=order.pk)
    assert order.fees.get(fee_type=OrderFee.FEE_TYPE_CANCELLATION).value == Decimal('3.00')
    assert fee == order.total == Decimal('3.00')
    assert order.status == Order.STATUS_PAID
    assert order.cancellation_date is not None
    assert order.pending_sum == Decimal('-7.00')
    assert not order.positions.exists()
    assert not order.refunds.exists()


@pytest.mark.django_db
def test_cancellation_review_offsetting_ticket_and_shipping_edits(cancellation_review_order_factory):
    order = cancellation_review_order_factory(extra_fees=((OrderFee.FEE_TYPE_SHIPPING, '6.00'),))
    order.event.settings.cancel_allow_user_paid_keep_fees = True
    assert order.user_cancel_fee == Decimal('10.00')
    assert order.user_partial_cancel_fee(Decimal('10.00')) == Decimal('4.08')
    cancel_order_positions(order.pk, [order.positions.first().pk])
    order = Order.objects.get(pk=order.pk)
    assert order.fees.get(fee_type=OrderFee.FEE_TYPE_CANCELLATION).value == Decimal('4.08')
    assert order.total == Decimal('20.08')
    assert order.user_cancel_fee == Decimal('10.00')

    manager = OrderChangeManager(order, None, notify=False)
    manager.change_price(order.positions.get(), Decimal('15.00'))
    manager.change_fee(order.fees.get(fee_type=OrderFee.FEE_TYPE_SHIPPING), Decimal('1.00'))
    manager.commit()
    order = Order.objects.get(pk=order.pk)
    assert order.total == Decimal('20.08')
    assert order.positions.get().price == Decimal('15.00')
    assert order.fees.get(fee_type=OrderFee.FEE_TYPE_SHIPPING).value == Decimal('1.00')
    fee = order.user_cancel_fee
    cancel_order(order.pk, cancellation_fee=fee, send_mail=False)
    order = Order.objects.get(pk=order.pk)
    assert order.fees.get(fee_type=OrderFee.FEE_TYPE_CANCELLATION).value == Decimal('8.58')
    assert fee == order.total == Decimal('8.58')
    assert order.pending_sum == Decimal('-17.42')
    assert not order.refunds.exists()


@pytest.mark.django_db
def test_cancellation_review_negative_fixed_partial_fee(cancellation_review_order_factory):
    order = cancellation_review_order_factory(percentage='20.00', fixed='-2.00')
    fee = order.user_partial_cancel_fee(Decimal('10.00'))
    cancel_order_positions(order.pk, [order.positions.first().pk])
    order = Order.objects.get(pk=order.pk)
    assert order.fees.get(fee_type=OrderFee.FEE_TYPE_CANCELLATION).value == Decimal('2.00')
    assert fee == Decimal('2.00')
    assert order.total == Decimal('12.00')
    assert order.pending_sum == Decimal('-8.00')


@pytest.mark.django_db
def test_cancellation_review_queries_use_event_scope(paid_cancellation_order, monkeypatch):
    order = paid_cancellation_order
    position_id = order.positions.first().pk
    order.event.settings.cancel_allow_user_paid_keep_fees = True
    reads = []
    writes = []
    bulk_update = type(order.all_positions.all()).bulk_update

    def capture_write(queryset, *args, **kwargs):
        writes.append(get_scope().copy())
        return bulk_update(queryset, *args, **kwargs)

    def capture_read(execute, sql, params, many, context):
        if '"base_orderfee"' in sql or '"base_orderposition"' in sql:
            reads.append(get_scope().copy())
        return execute(sql, params, many, context)

    monkeypatch.setattr(type(order.all_positions.all()), 'bulk_update', capture_write)
    with scope(event=None), scopes_disabled(), connection.execute_wrapper(capture_read):
        assert order.user_cancel_fee == Decimal('4.00')
    with scope(event=None), scopes_disabled():
        cancel_order_positions(order.pk, [position_id])

    assert reads and writes
    assert all(active.get('event') == order.event for active in reads + writes)
    assert all(active.get('organizer') == order.event.organizer for active in reads + writes)
