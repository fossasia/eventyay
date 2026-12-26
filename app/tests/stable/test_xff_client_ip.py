from types import SimpleNamespace

from django.test import override_settings

from eventyay.helpers.http import get_client_ip


@override_settings(TRUST_X_FORWARDED_FOR=True)
def test_get_client_ip_uses_rightmost_xff_hop():
    req = SimpleNamespace(
        META={'REMOTE_ADDR': '10.0.0.1'},
        headers={'x-forwarded-for': '203.0.113.9, 198.51.100.4'},
    )
    assert get_client_ip(req) == '198.51.100.4'
