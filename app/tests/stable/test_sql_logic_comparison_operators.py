from types import SimpleNamespace

import pytest
from django_scopes import scopes_disabled

from eventyay.base.models import OrderPosition
from eventyay.base.services.checkin import SQLLogic


def compile_rule(rule):
    expression = SQLLogic(SimpleNamespace()).apply(rule)
    with scopes_disabled():
        return str(OrderPosition.objects.filter(expression).query)


@pytest.mark.parametrize(
    ('operator', 'sql_fragment'),
    [
        ('<', '(1 < 2)'),
        ('<=', '(1 <= 2)'),
        ('>', '(1 > 2)'),
        ('>=', '(1 >= 2)'),
        ('==', '(1 = 2)'),
    ],
)
def test_sql_logic_preserves_comparison_operator(operator, sql_fragment):
    assert sql_fragment in compile_rule({operator: [1, 2]})


def test_sql_logic_lower_equal_than_is_not_strict():
    query = compile_rule({'<=': [3, 3]})
    assert '(3 <= 3)' in query
    assert '(3 < 3)' not in query
