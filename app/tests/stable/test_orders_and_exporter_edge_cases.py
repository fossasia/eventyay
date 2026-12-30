from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from django.db import DatabaseError
from django_scopes import scope

from eventyay.base.exporter import excel_safe
from eventyay.base.models import Order, OrderPayment, Product
from eventyay.base.models.orders import OrderPosition


def test_excel_safe_decodes_bytes_and_strips_illegal_chars():
    assert excel_safe(b'hello') == 'hello'
    assert excel_safe(b'bad\x00char') == 'badchar'


def test_order_position_address_format_handles_null_country():
    pos = SimpleNamespace(
        attendee_name='Ada', company='Lab', street='1 Main',
        zipcode='12345', city='Berlin', state_for_address='', country=None,
    )
    assert OrderPosition.address_format(pos) == 'Ada\nLab\n1 Main\n12345 Berlin'


def test_ticket_download_available_handles_none_order_download_date():
    order = SimpleNamespace(
        event=SimpleNamespace(
            settings=SimpleNamespace(
                ticket_download=True,
                ticket_download_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
            )
        ),
        ticket_download_date=None,
        status=Order.STATUS_PAID,
    )
    assert Order.ticket_download_available.fget(order) is True


def test_invoice_counter_length_setting_has_upper_bound():
    from eventyay.base.configurations.default_setting import DEFAULT_SETTINGS

    assert DEFAULT_SETTINGS['invoice_numbers_counter_length']['form_kwargs']['max_value'] == 19


@pytest.mark.django_db
def test_payment_confirm_keeps_confirmed_state_when_invoice_generation_fails(event, monkeypatch):
    event.settings.set('invoice_generate', 'paid')
    with scope(event=event, organizer=event.organizer):
        product = Product.objects.create(event=event, name='Ticket', default_price=Decimal('10.00'))
        order = Order.objects.create(
            event=event,
            status=Order.STATUS_PENDING,
            total=Decimal('10.00'),
            email='buyer@example.com',
        )
        order.positions.create(product=product, price=Decimal('10.00'))
        payment = order.payments.create(
            provider='manual',
            amount=Decimal('10.00'),
            state=OrderPayment.PAYMENT_STATE_CREATED,
        )

    def fail_generate(*args, **kwargs):
        raise DatabaseError('simulated invoice persistence failure')

    monkeypatch.setattr('eventyay.base.services.invoices.generate_invoice', fail_generate)
    payment.confirm(send_mail=False)

    payment.refresh_from_db()
    order.refresh_from_db()
    assert payment.state == OrderPayment.PAYMENT_STATE_CONFIRMED
    assert order.status == Order.STATUS_PAID
    assert not order.invoices.exists()