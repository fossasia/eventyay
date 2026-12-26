from types import SimpleNamespace
from unittest.mock import patch

from django.test import override_settings

from eventyay.helpers.http import get_client_ip, is_public_url, smtp_reachable


def test_is_public_url_blocks_private_and_loopback():
    assert is_public_url('file:///etc/passwd') is False
    with patch('eventyay.helpers.http.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('127.0.0.1', 0))]):
        assert is_public_url('http://localhost/hook') is False
    with patch('eventyay.helpers.http.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('93.184.216.34', 0))]):
        assert is_public_url('https://example.com/hook') is True


@patch('eventyay.helpers.http.cache.get', return_value=None)
@patch('eventyay.helpers.http.socket.create_connection')
@patch('eventyay.helpers.http.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('169.254.169.254', 25))])
def test_smtp_reachable_blocks_link_local(mock_gai, mock_conn, mock_cache):
    assert smtp_reachable('169.254.169.254', 25) is False
    mock_conn.assert_not_called()


@override_settings(TRUST_X_FORWARDED_FOR=True)
def test_get_client_ip_uses_rightmost_xff_hop():
    req = SimpleNamespace(META={'REMOTE_ADDR': '10.0.0.1'}, headers={'x-forwarded-for': '203.0.113.9, 198.51.100.4'})
    assert get_client_ip(req) == '198.51.100.4'
