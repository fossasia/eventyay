from types import SimpleNamespace

from eventyay.base.exporter import excel_safe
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
