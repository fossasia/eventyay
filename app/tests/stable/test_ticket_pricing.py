import json
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django_scopes import scope

from eventyay.base.models import Event, InvoiceAddress, Product, TaxRule, Voucher
from eventyay.base.models.product import SubEventProduct, SubEventProductVariation
from eventyay.base.services.pricing import get_price


@pytest.fixture
def product():
    # Pricing only needs currency and product attributes, except for persisted subevent overrides.
    return Product(event=Event(currency='EUR'), default_price=Decimal('23.00'))


@pytest.mark.parametrize(
    ('variation_price', 'product_override', 'variation_override', 'expected'),
    [
        (None, None, None, '23'),
        (None, '24', '26', '26'),
        (None, '24', None, '24'),
        (None, None, '26', '26'),
        ('25', '24', None, '25'),
        ('25', '24', '26', '26'),
        ('25', '24', '0', '0'),
    ],
)
def test_subevent_price_precedence(event, variation_price, product_override, variation_override, expected):
    with scope(event=event, organizer=event.organizer):
        event.has_subevents = True
        event.save()
        subevent = event.subevents.create(name='Saturday', date_from=event.date_from)
        product = event.products.create(name='Ticket', default_price=Decimal('23'))
        price = Decimal(variation_price) if variation_price else None
        variation = product.variations.create(value='Premium', default_price=price)
        assert get_price(product).gross == 23
        assert get_price(product, variation=variation).gross == Decimal(variation_price or '23')
        assert get_price(product, subevent=subevent).gross == 23
        assert get_price(product, variation=variation, subevent=subevent).gross == Decimal(variation_price or '23')

        if product_override is None and variation_override is None:
            SubEventProduct.objects.create(product=product, subevent=subevent, price=None)
            SubEventProductVariation.objects.create(variation=variation, subevent=subevent, price=None)
        if product_override is not None:
            SubEventProduct.objects.create(product=product, subevent=subevent, price=Decimal(product_override))
        if variation_override is not None:
            SubEventProductVariation.objects.create(
                variation=variation, subevent=subevent, price=Decimal(variation_override)
            )
        subevent = event.subevents.get(pk=subevent.pk)
        assert get_price(product, subevent=subevent).gross == Decimal(product_override or '23')
        assert get_price(product, variation=variation, subevent=subevent).gross == Decimal(expected)


@pytest.mark.parametrize(
    ('mode', 'value', 'expected'),
    [('set', None, '23'), ('set', 12, '12'), ('subtract', 12, '11'), ('subtract', 25, '0'), ('percent', 10, '20.70')],
)
def test_voucher_price(product, mode, value, expected):
    voucher = Voucher(code='PROMO', event=product.event, price_mode=mode, value=Decimal(value) if value else None)
    assert get_price(product, voucher=voucher).gross == Decimal(expected)


def test_custom_price_validation(product):
    assert get_price(product, custom_price=Decimal('42')).gross == 23
    product.free_price = True
    with pytest.raises(ValueError, match='price_too_low'):
        get_price(product, custom_price=Decimal('12'))
    assert get_price(product, custom_price=Decimal('12'), validate_free_price_bounds=False).gross == 23
    for price in (Decimal('42'), '42,00', 42.0):
        assert get_price(product, custom_price=price).gross == 42
    with pytest.raises(ValueError, match='price_too_high'):
        get_price(product, custom_price=Decimal('200000000'))
    product.tax_rule = TaxRule(rate=Decimal('19'))
    assert get_price(product, custom_price=Decimal('100'), custom_price_is_net=True).gross == 119


def test_custom_price_cannot_undercut_overrides(event):
    with scope(event=event, organizer=event.organizer):
        product = event.products.create(name='Ticket', default_price=Decimal('23'), free_price=True)
        variation = product.variations.create(value='Premium', default_price=Decimal('50'))
        subevent = event.subevents.create(name='Saturday', date_from=event.date_from)
        SubEventProduct.objects.create(product=product, subevent=subevent, price=Decimal('50'))
        voucher = Voucher(code='PROMO', event=event, price_mode='set', value=Decimal('50'))
        for override in ({'voucher': voucher}, {'variation': variation}, {'subevent': subevent}):
            with pytest.raises(ValueError, match='price_too_low'):
                get_price(product, custom_price=Decimal('40'), **override)
            assert (
                get_price(product, custom_price=Decimal('40'), validate_free_price_bounds=False, **override).gross == 50
            )


@pytest.mark.parametrize(
    ('amount', 'rate', 'included', 'net', 'gross'),
    [
        (100, None, True, '100', '100'),
        (100, 19, False, '100', '119'),
        (119, 19, True, '100', '119'),
        (100, 10, True, '90.91', '100'),
        (100, 10, False, '100', '110'),
    ],
)
def test_price_breakdown(product, amount, rate, included, net, gross):
    product.default_price = Decimal(amount)
    if rate:
        product.tax_rule = TaxRule(rate=Decimal(rate), price_includes_tax=included)
    price = get_price(product)
    assert price.net == Decimal(net)
    assert price.gross == Decimal(gross)
    assert price.tax == Decimal(gross) - Decimal(net)
    assert price.rate == (rate or 0)


@pytest.mark.parametrize(
    ('country', 'business', 'vat_valid', 'enabled', 'reverse', 'rate'),
    [
        ('', False, None, True, False, 19),
        ('', True, True, True, False, 19),
        ('DE', False, None, True, False, 19),
        ('DE', True, None, True, False, 19),
        ('DE', True, True, True, False, 19),
        ('AT', False, None, True, False, 19),
        ('AT', True, None, True, False, 19),
        ('AT', True, False, True, False, 19),
        ('AT', True, True, True, True, 0),
        ('AT', True, True, False, False, 19),
        ('US', False, None, True, False, 0),
        ('US', True, None, True, False, 0),
        ('US', True, True, True, False, 0),
    ],
)
def test_reverse_charge_pricing(product, country, business, vat_valid, enabled, reverse, rate):
    product.default_price = Decimal('100')
    product.tax_rule = TaxRule(
        rate=Decimal('19'), price_includes_tax=False, eu_reverse_charge=enabled, home_country='DE'
    )
    address = InvoiceAddress(
        country=country,
        is_business=business,
        vat_id=f'{country}1234' if vat_valid is not None else '',
        vat_id_validated=bool(vat_valid),
    )
    assert product.tax_rule.is_reverse_charge(address) is reverse
    assert product.tax_rule.tax_rate_for(address) == rate
    assert get_price(product, invoice_address=address).gross == 100 + rate


def test_missing_billing_address_keeps_default_rate():
    rule = TaxRule(rate=Decimal('10'), eu_reverse_charge=True, home_country='DE')
    assert not rule.is_reverse_charge(None)
    assert rule.tax_rate_for(None) == 10


@pytest.mark.parametrize(
    ('country', 'customer', 'action', 'rate', 'consumer', 'business', 'verified', 'outside_eu'),
    [
        ('ZZ', '', 'no', None, 0, 0, 0, 0),
        ('EU', '', 'no', None, 0, 0, 0, 10),
        ('AT', '', 'no', None, 0, 0, 10, 10),
        ('ZZ', 'individual', 'no', None, 0, 10, 10, 10),
        ('ZZ', 'business', 'no', None, 10, 0, 0, 0),
        ('EU', 'business_vat_id', 'reverse', None, 10, 10, 0, 10),
        ('EU', 'business_vat_id', 'vat', '100', 10, 10, 100, 10),
    ],
)
def test_custom_tax_rules(country, customer, action, rate, consumer, business, verified, outside_eu):
    rules = [{'country': country, 'address_type': customer, 'action': action, 'rate': rate}]
    rule = TaxRule(rate=Decimal('10'), custom_rules=json.dumps(rules))
    for address, expected in [
        (InvoiceAddress(country='AT', is_business=False), consumer),
        (InvoiceAddress(country='AT', is_business=True), business),
        (InvoiceAddress(country='DE', is_business=True, vat_id='DE1234', vat_id_validated=True), verified),
        (InvoiceAddress(country='US', is_business=True), outside_eu),
    ]:
        assert rule.tax_rate_for(address) == expected
        assert rule.is_reverse_charge(address) is (action == 'reverse' and expected == 0)


def test_first_matching_rule_overrides_reverse_charge():
    rules = [{'country': 'ZZ', 'address_type': '', 'action': action} for action in ('vat', 'reverse')]
    rule = TaxRule(rate=Decimal('10'), eu_reverse_charge=True, home_country='DE', custom_rules=json.dumps(rules))
    address = InvoiceAddress(country='AT', is_business=True, vat_id='AT1234', vat_id_validated=True)
    assert not rule.is_reverse_charge(address)
    assert rule.tax_rate_for(address) == 10


@pytest.mark.parametrize(('included', 'expected'), [(True, '168.06'), (False, '200')])
def test_country_rate_uses_net_price(product, included, expected):
    product.default_price = Decimal('100')
    product.tax_rule = TaxRule(
        rate=Decimal('19'),
        price_includes_tax=included,
        custom_rules=json.dumps([{'country': 'BE', 'address_type': '', 'action': 'vat', 'rate': '100'}]),
    )
    assert get_price(product, invoice_address=InvoiceAddress(country='BE')).gross == Decimal(expected)


def test_blocked_country_prevents_sale(product):
    product.tax_rule = TaxRule(
        rate=Decimal('19'),
        custom_rules=json.dumps([{'country': 'BE', 'address_type': '', 'action': 'block'}]),
    )
    with pytest.raises(TaxRule.SaleNotAllowed):
        get_price(product, invoice_address=InvoiceAddress(country='BE'))


def test_tax_rate_bounds_survive_direct_writes(event):
    with scope(event=event, organizer=event.organizer):
        for rate in (-1, 101):
            rule = TaxRule(event=event, rate=Decimal(rate), name='Invalid')
            with pytest.raises(ValidationError) as exc:
                rule.full_clean()
            assert 'rate' in exc.value.message_dict
            with pytest.raises(IntegrityError, match='tax_rate_between_0_and_100'), transaction.atomic():
                rule.save()
        for rate in (0, 19, 100):
            rule = TaxRule(event=event, rate=Decimal(rate), name='Valid')
            rule.full_clean()
            rule.save()
            assert event.tax_rules.get(pk=rule.pk).rate == rate
