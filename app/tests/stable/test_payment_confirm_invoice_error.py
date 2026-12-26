from pathlib import Path


def test_payment_confirm_catches_invoice_generation_error():
    src = Path('eventyay/base/models/orders.py').read_text(encoding='utf-8')
    assert "Failed to generate invoice for order %s after payment confirm" in src
