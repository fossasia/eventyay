from datetime import timedelta

import pytest
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Order, OrderPosition
from eventyay.base.services.checkin import SQLLogic


def test_entry_limit_includes_equality_only_for_inclusive_rule(event, organizer):
    with scope(event=event, organizer=organizer):
        checkin_list = event.checkin_lists.create(name='Gate', all_products=True)
        product = event.products.create(name='Ticket', default_price=3, admission=True)
        order = Order.objects.create(
            event=event,
            code='GATE1',
            status=Order.STATUS_PAID,
            datetime=now(),
            expires=now() + timedelta(days=1),
            total=3,
        )
        position = OrderPosition.objects.create(order=order, product=product, price=3, positionid=1)
        positions = OrderPosition.objects.filter(pk=position.pk)
        logic = SQLLogic(checkin_list)
        inclusive = logic.apply({'<=': [{'var': 'entries_number'}, 1]})
        strict = logic.apply({'<': [{'var': 'entries_number'}, 1]})

        assert positions.filter(inclusive).exists()
        position.checkins.create(list=checkin_list)
        assert positions.filter(inclusive).exists()
        assert not positions.filter(strict).exists()
        position.checkins.create(list=checkin_list)
        assert not positions.filter(inclusive).exists()


@pytest.mark.parametrize(
    ('operator', 'expected'),
    [
        ('<', [True, False, False]),
        ('<=', [True, True, False]),
        ('==', [False, True, False]),
        ('>=', [False, True, True]),
        ('>', [False, False, True]),
    ],
)
def test_checkin_comparison_operators(event, organizer, operator, expected):
    with scope(event=event, organizer=organizer):
        checkin_list = event.checkin_lists.create(name='Gate', all_products=True)
        logic = SQLLogic(checkin_list)
        assert [
            event.checkin_lists.filter(logic.apply({operator: [value, 3]})).exists() for value in (2, 3, 4)
        ] == expected
