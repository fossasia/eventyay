from types import SimpleNamespace

from eventyay.base.models.orders import OrderPosition


def test_address_format_handles_none_country():
    pos = SimpleNamespace(
        attendee_name='Ada',
        company='Lab',
        street='1 Main',
        zipcode='12345',
        city='Berlin',
        state_for_address='',
        country=None,
    )
    assert OrderPosition.address_format(pos) == 'Ada\nLab\n1 Main\n12345 Berlin'
