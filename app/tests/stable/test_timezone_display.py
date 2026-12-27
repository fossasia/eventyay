import pytest

from eventyay.helpers.timezone import format_timezone_name, get_browser_timezone


@pytest.mark.parametrize(
    'browser, fallback, identifier, label',
    [
        ('Asia/Ho_Chi_Minh', 'UTC', 'Asia/Ho_Chi_Minh', 'Asia/Ho Chi Minh'),
        (None, 'Europe/London', 'Europe/London', 'Europe/London'),
        ('invalid', 'unknown', 'UTC', 'UTC'),
    ],
)
def test_timezone_display_preserves_resolvable_identifier(browser, fallback, identifier, label):
    zone = get_browser_timezone(browser, fallback)
    assert zone.key == identifier
    assert format_timezone_name(zone.key) == label


def test_missing_timezone_is_displayed_as_blank():
    assert format_timezone_name(None) == ''
