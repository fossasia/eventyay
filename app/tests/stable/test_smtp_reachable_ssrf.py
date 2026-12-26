from unittest.mock import patch

from eventyay.helpers.http import smtp_reachable


@patch('eventyay.helpers.http.cache.get', return_value=None)
@patch('eventyay.helpers.http.socket.create_connection')
@patch('eventyay.helpers.http.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('127.0.0.1', 25))])
def test_smtp_reachable_blocks_loopback(mock_gai, mock_conn, mock_cache):
    assert smtp_reachable('localhost', 25) is False
    mock_conn.assert_not_called()
