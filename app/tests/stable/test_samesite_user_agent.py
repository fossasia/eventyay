import pytest

from eventyay.helpers.cookies import should_send_same_site_none


MAC = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_14_6) AppleWebKit/605.1.15 (KHTML, like Gecko)'


@pytest.mark.parametrize(
    ('user_agent', 'expected'),
    [
        ('Mozilla/5.0 (iPhone; CPU iPhone OS 12_5_7 like Mac OS X) AppleWebKit/605.1.15', False),
        ('Mozilla/5.0 (iPad; CPU OS 13_0 like Mac OS X) AppleWebKit/605.1.15', True),
        (MAC, False),
        (f'{MAC} Version/12.1.2 Safari/605.1.15', False),
        (f'{MAC} Chrome/120.0.0.0 Safari/537.36', True),
        ('Mozilla/5.0 Chrome/51.0.0.0', False),
        ('Mozilla/5.0 Chromium/67.0.0.0', True),
        ('UCBrowser/12.13.1', False),
        ('UCBrowser/12.13.2', True),
        ('UCBrowser/unknown', False),
        ('UnknownBrowser/1.0 ' * 100, False),
    ],
)
def test_same_site_none_browser_compatibility(user_agent, expected):
    assert should_send_same_site_none(user_agent) is expected
