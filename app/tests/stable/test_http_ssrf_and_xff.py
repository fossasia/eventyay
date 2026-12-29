from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests
from django.test import override_settings
from urllib3.exceptions import NewConnectionError

from eventyay.base.services.mail import convert_image_to_cid
from eventyay.helpers.http import (
    _SafeHTTPConnection,
    get_client_ip,
    is_public_url,
    safe_outbound_request,
    smtp_reachable,
)


def _gai(ip: str):
    return [(2, 1, 6, '', (ip, 0))]


def test_is_public_url_blocks_private_and_loopback():
    assert is_public_url('file:///etc/passwd') is False
    with patch('eventyay.helpers.http.socket.getaddrinfo', return_value=_gai('127.0.0.1')):
        assert is_public_url('http://localhost/hook') is False
    with patch('eventyay.helpers.http.socket.getaddrinfo', return_value=_gai('93.184.216.34')):
        assert is_public_url('https://example.com/hook') is True


def test_safe_http_connection_pins_vetted_ip_and_blocks_rebinding():
    conn = _SafeHTTPConnection('example.com', 80)
    fake_sock = MagicMock()
    with (
        patch('eventyay.helpers.http.socket.getaddrinfo', return_value=_gai('93.184.216.34')),
        patch('eventyay.helpers.http.urllib3_connection.create_connection', return_value=fake_sock) as mock_conn,
    ):
        assert conn._new_conn() is fake_sock
        assert mock_conn.call_args.args[0] == ('93.184.216.34', 80)

    with (
        patch('eventyay.helpers.http.socket.getaddrinfo', return_value=_gai('169.254.169.254')),
        patch('eventyay.helpers.http.urllib3_connection.create_connection') as mock_conn,
    ):
        with pytest.raises(NewConnectionError):
            conn._new_conn()
        mock_conn.assert_not_called()


def test_safe_outbound_request_blocks_redirect_to_private_ip():
    redirect_resp = MagicMock(status_code=302, headers={'location': 'http://127.0.0.1/secret'})
    with (
        patch('eventyay.helpers.http.socket.getaddrinfo', side_effect=[_gai('93.184.216.34'), _gai('127.0.0.1')]),
        patch('eventyay.helpers.http.requests.Session.request', return_value=redirect_resp) as mock_req,
    ):
        with pytest.raises(requests.RequestException, match='Blocked non-public outbound target'):
            safe_outbound_request('GET', 'https://example.com/img.png', allow_redirects=True)
        assert mock_req.call_count == 1
        assert mock_req.call_args.kwargs['allow_redirects'] is False


def test_safe_outbound_request_follows_public_redirect_and_preserves_no_redirect():
    redirect_resp = MagicMock(status_code=302, headers={'location': 'https://cdn.example.com/img.png'})
    final_resp = MagicMock(status_code=200, headers={}, content=b'PNG')
    with (
        patch('eventyay.helpers.http.socket.getaddrinfo', return_value=_gai('93.184.216.34')),
        patch('eventyay.helpers.http.requests.Session.request', side_effect=[redirect_resp, final_resp]) as mock_req,
    ):
        res = safe_outbound_request('GET', 'https://example.com/img.png', allow_redirects=True)
        assert res is final_resp
        assert mock_req.call_count == 2
        assert mock_req.call_args_list[1].args == ('GET', 'https://cdn.example.com/img.png')

    with (
        patch('eventyay.helpers.http.socket.getaddrinfo', return_value=_gai('93.184.216.34')),
        patch('eventyay.helpers.http.requests.Session.request', return_value=redirect_resp) as mock_req,
    ):
        res = safe_outbound_request('POST', 'https://example.com/hook', allow_redirects=False)
        assert res is redirect_resp
        assert mock_req.call_count == 1


def test_convert_image_to_cid_uses_safe_outbound_request():
    with patch('eventyay.helpers.http.safe_outbound_request', side_effect=requests.RequestException('blocked')) as mock_req:
        assert convert_image_to_cid('https://example.com/redirect.png', 'cid1') is None
        mock_req.assert_called_once_with(
            'GET', 'https://example.com/redirect.png', verify=True, timeout=15, allow_redirects=True
        )


@patch('eventyay.helpers.http.cache.get', return_value=None)
@patch('eventyay.helpers.http.socket.create_connection')
@patch('eventyay.helpers.http.socket.getaddrinfo', return_value=_gai('169.254.169.254'))
def test_smtp_reachable_blocks_link_local(mock_gai, mock_conn, mock_cache):
    assert smtp_reachable('169.254.169.254', 25) is False
    mock_conn.assert_not_called()


@patch('eventyay.helpers.http.cache.set')
@patch('eventyay.helpers.http.cache.get', return_value=None)
@patch('eventyay.helpers.http.socket.create_connection')
@patch('eventyay.helpers.http.socket.getaddrinfo', return_value=_gai('93.184.216.34'))
def test_smtp_reachable_connects_to_vetted_ip(mock_gai, mock_conn, mock_cache_get, mock_cache_set):
    mock_conn.return_value.__enter__ = MagicMock(return_value=None)
    mock_conn.return_value.__exit__ = MagicMock(return_value=False)
    assert smtp_reachable('mail.example.com', 25) is True
    assert mock_conn.call_args.args[0] == ('93.184.216.34', 25)


@override_settings(TRUST_X_FORWARDED_FOR=True)
def test_get_client_ip_uses_rightmost_xff_hop():
    req = SimpleNamespace(META={'REMOTE_ADDR': '10.0.0.1'}, headers={'x-forwarded-for': '203.0.113.9, 198.51.100.4'})
    assert get_client_ip(req) == '198.51.100.4'


@patch('eventyay.helpers.http.cache.set')
@patch('eventyay.helpers.http.cache.get', return_value=None)
@patch('eventyay.helpers.http.socket.create_connection')
@patch('eventyay.helpers.http.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('93.184.216.34', 0)), (2, 1, 6, '', ('93.184.216.35', 0))])
def test_smtp_reachable_tries_remaining_vetted_ips_on_oserror(mock_gai, mock_conn, mock_cache_get, mock_cache_set):
    ok_ctx = MagicMock()
    ok_ctx.__enter__ = MagicMock(return_value=None)
    ok_ctx.__exit__ = MagicMock(return_value=False)
    mock_conn.side_effect = [OSError('unreachable'), ok_ctx]
    assert smtp_reachable('mail.example.com', 25) is True
    assert [c.args[0] for c in mock_conn.call_args_list] == [('93.184.216.34', 25), ('93.184.216.35', 25)]
