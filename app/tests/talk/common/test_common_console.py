import pytest

from eventyay.common.text.console import get_separator


@pytest.mark.parametrize(
    "args,expected",
    (
        (
            (False, True, True, False),
            "┬",
        ),
        (
            (True, False, False, True),
            "┴",
        ),
        (
            (False, False, True, True),
            "┤",
        ),
        (
            (True, True, False, False),
            "├",
        ),
        (
            (False, True, False, True),
            "┼",
        ),
        (
            (True, False, True, False),
            "┼",
        ),
        (
            (True, True, True, True),
            "┼",
        ),
        (
            (False, True, True, True),
            "┼",
        ),
        (
            (True, False, True, True),
            "┼",
        ),
        (
            (True, True, False, True),
            "┼",
        ),
        (
            (True, True, True, False),
            "┼",
        ),
    ),
)
def test_get_separatro(args, expected):
    assert get_separator(*args) == expected
