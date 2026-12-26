from pathlib import Path


def test_recalculate_taxes_sets_invoice_dirty():
    src = Path('eventyay/base/services/orders.py').read_text(encoding='utf-8')
    idx = src.index('def recalculate_taxes(')
    end = src.index('def cancel_fee(', idx)
    assert 'self._invoice_dirty = True' in src[idx:end]
