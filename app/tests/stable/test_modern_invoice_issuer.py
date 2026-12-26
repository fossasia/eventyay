from pathlib import Path


def test_modern_invoice_renderer_checks_full_address():
    src = Path('eventyay/base/invoice.py').read_text(encoding='utf-8')
    assert 'if not self.invoice.address_invoice_from.strip():' in src
