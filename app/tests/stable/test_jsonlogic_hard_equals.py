import pytest

from eventyay.helpers.jsonlogic import Logic


@pytest.mark.parametrize(
    ('left', 'right'),
    [
        (True, True),
        (False, False),
        (1, 1),
        ('1', '1'),
        (None, None),
        ([1], [1]),
    ],
)
def test_hard_equals_accepts_same_type_and_value(left, right):
    assert Logic().apply({'===': [left, right]}, {}) is True


@pytest.mark.parametrize(
    ('left', 'right'),
    [
        (True, 1),
        (1, True),
        (False, 0),
        (0, False),
        (True, 1.0),
        (1.0, True),
        (1, '1'),
        ('1', 1),
        (None, False),
        ([1], ['1']),
    ],
)
def test_hard_equals_rejects_different_types(left, right):
    assert Logic().apply({'===': [left, right]}, {}) is False


@pytest.mark.parametrize(
    ('left', 'right', 'expected'),
    [
        (True, 1, True),
        (1, True, True),
        (False, 0, True),
        (True, True, False),
        (1, 1, False),
    ],
)
def test_not_hard_equals_negates_strict_equality(left, right, expected):
    assert Logic().apply({'!==': [left, right]}, {}) is expected
