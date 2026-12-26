from pathlib import Path


def test_change_price_and_fee_pass_invoice_address():
    src = Path('eventyay/base/services/orders.py').read_text(encoding='utf-8')
    assert "tax_rule.tax(price, base_price_is='gross', invoice_address=self._invoice_address)" in src
    assert "(fee.tax_rule or TaxRule.zero()).tax(value, base_price_is='gross', invoice_address=self._invoice_address)" in src
