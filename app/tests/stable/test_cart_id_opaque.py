from types import SimpleNamespace
from unittest.mock import patch

from eventyay.presale.views.cart import generate_cart_id


@patch('eventyay.presale.views.cart.CartPosition.objects.filter')
def test_generate_cart_id_does_not_embed_session_key(mock_filter):
    mock_filter.return_value.exists.return_value = False
    req = SimpleNamespace(session=SimpleNamespace(session_key='SECRET_SESSION_KEY_123', create=lambda: None))
    cart_id = generate_cart_id(request=req)
    assert 'SECRET_SESSION_KEY_123' not in cart_id
    assert '@' not in cart_id
    assert len(cart_id) == 48
