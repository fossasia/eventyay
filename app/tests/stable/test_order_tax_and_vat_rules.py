from decimal import Decimal

from eventyay.base.models.tax import TaxRule


def test_zero_tax_rule_clamps_bundle_subtraction():
    tr = TaxRule(name='Zero', rate=Decimal('0.00'))
    tp = tr.tax(Decimal('5.00'), subtract_from_gross=Decimal('10.00'))
    assert tp.gross == Decimal('0.00')
    assert tp.net == Decimal('0.00')


def test_net_tax_rule_clamps_bundle_subtraction():
    tr = TaxRule(name='VAT', rate=Decimal('19.00'), price_includes_tax=False)
    tp = tr.tax(Decimal('5.00'), base_price_is='net', subtract_from_gross=Decimal('10.00'))
    assert tp.gross == Decimal('0.00')
    assert tp.net == Decimal('0.00')
