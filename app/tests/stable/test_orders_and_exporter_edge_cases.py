from datetime import datetime, timezone
from types import SimpleNamespace

from eventyay.base.exporter import excel_safe
from eventyay.base.models.orders import Order, OrderPosition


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
