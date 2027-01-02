from eventyay.helpers.jsonlogic_query import (
    GreaterEqualThan,
    GreaterThan,
    LowerEqualThan,
    LowerThan,
)


def test_comparison_arg_joiners():
    assert LowerEqualThan.arg_joiner == ' <= '
    assert LowerThan.arg_joiner == ' < '
    assert GreaterEqualThan.arg_joiner == ' >= '
    assert GreaterThan.arg_joiner == ' > '
