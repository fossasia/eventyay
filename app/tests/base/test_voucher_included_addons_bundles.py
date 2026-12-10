from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django_scopes import scopes_disabled

from eventyay.base.models import CartPosition, Event, Organizer, Quota, Voucher
from eventyay.base.models.product import Product, ProductAddOn, ProductBundle, ProductCategory
from eventyay.base.services.cart import CartManager
from eventyay.base.services.pricing import get_price

CART_ID = 'voucher-included-test'


@pytest.fixture
def setup(db):
    organizer = Organizer.objects.create(name='Org', slug='voucherorg')
    event = Event.objects.create(
        organizer=organizer,
        name='Event',
        slug='voucherevent',
        date_from=timezone.now() + timedelta(days=10),
        currency='EUR',
        live=True,
    )
    with scopes_disabled():
        ticket = Product.objects.create(event=event, name='Ticket', default_price=Decimal('23.00'))
        workshops = ProductCategory.objects.create(event=event, name='Workshops', is_addon=True)
        workshop = Product.objects.create(
            event=event, name='Workshop', category=workshops, default_price=Decimal('12.00')
        )
        transport = Product.objects.create(
            event=event, name='Transport', default_price=Decimal('2.50'), require_bundling=True
        )
        quota = Quota.objects.create(event=event, name='Quota', size=10)
        quota.products.add(ticket, workshop, transport)
        ProductAddOn.objects.create(base_product=ticket, addon_category=workshops)
        ProductBundle.objects.create(
            base_product=ticket, bundled_product=transport, designated_price=Decimal('1.50'), count=1
        )
        yield event, ticket, workshop, transport


def _add_ticket(event, ticket, voucher=None):
    cm = CartManager(event=event, cart_id=CART_ID)
    item = {'product': ticket.pk, 'variation': None, 'count': 1}
    if voucher:
        item['voucher'] = voucher.code
    cm.add_new_products([item])
    cm.commit()
    return CartPosition.objects.get(cart_id=CART_ID, addon_to__isnull=True)


def test_bundle_keeps_designated_price_without_option(setup):
    event, ticket, _, _ = setup
    with scopes_disabled():
        voucher = event.vouchers.create(code='PLAIN', product=ticket)
        cp = _add_ticket(event, ticket, voucher)
        bundled = cp.addons.get(is_bundled=True)
        assert cp.price == Decimal('21.50')
        assert bundled.price == Decimal('1.50')


def test_all_bundles_included_makes_bundles_free(setup):
    event, ticket, _, _ = setup
    with scopes_disabled():
        voucher = event.vouchers.create(code='BUNDLE', product=ticket, all_bundles_included=True)
        cp = _add_ticket(event, ticket, voucher)
        bundled = cp.addons.get(is_bundled=True)
        assert cp.price == Decimal('23.00')
        assert bundled.price == Decimal('0.00')


def test_all_addons_included_makes_addons_free(setup):
    event, ticket, workshop, _ = setup
    with scopes_disabled():
        voucher = event.vouchers.create(code='ADDON', product=ticket, all_addons_included=True)
        cp = _add_ticket(event, ticket, voucher)
        cm = CartManager(event=event, cart_id=CART_ID)
        cm.set_addons([{'addon_to': cp.pk, 'product': workshop.pk, 'variation': None}])
        cm.commit()
        addon = cp.addons.get(is_bundled=False)
        assert addon.price == Decimal('0.00')


def test_addons_charged_without_option(setup):
    event, ticket, workshop, _ = setup
    with scopes_disabled():
        cp = _add_ticket(event, ticket)
        cm = CartManager(event=event, cart_id=CART_ID)
        cm.set_addons([{'addon_to': cp.pk, 'product': workshop.pk, 'variation': None}])
        cm.commit()
        addon = cp.addons.get(is_bundled=False)
        assert addon.price == Decimal('12.00')


def test_all_addons_included_frees_products_from_addon_category(setup):
    event, ticket, workshop, _ = setup
    with scopes_disabled():
        voucher = event.vouchers.create(code='ADDONPRICE', product=ticket, all_addons_included=True)
        cp = _add_ticket(event, ticket, voucher)
        assert get_price(workshop, addon_to=cp).gross == Decimal('0.00')


def test_all_addons_included_does_not_free_non_addon_products(setup):
    event, ticket, _, transport = setup
    with scopes_disabled():
        vip = Product.objects.create(event=event, name='VIP', default_price=Decimal('500.00'))
        voucher = event.vouchers.create(code='NOTADDON', product=ticket, all_addons_included=True)
        cp = _add_ticket(event, ticket, voucher)
        assert get_price(vip, addon_to=cp).gross == Decimal('500.00')
        assert get_price(ticket, addon_to=cp).gross == Decimal('23.00')
        assert get_price(transport, addon_to=cp).gross == Decimal('2.50')


def test_apply_voucher_later_frees_existing_addons_and_bundles(setup):
    event, ticket, workshop, _ = setup
    with scopes_disabled():
        cp = _add_ticket(event, ticket)
        cm = CartManager(event=event, cart_id=CART_ID)
        cm.set_addons([{'addon_to': cp.pk, 'product': workshop.pk, 'variation': None}])
        cm.commit()
        voucher = event.vouchers.create(
            code='BOTH', product=ticket, all_addons_included=True, all_bundles_included=True
        )
        cm = CartManager(event=event, cart_id=CART_ID)
        cm.apply_voucher(voucher.code)
        cm.commit()
        cp.refresh_from_db()
        assert cp.voucher == voucher
        assert cp.price == Decimal('23.00')
        assert all(a.price == Decimal('0.00') for a in cp.addons.all())


@pytest.mark.parametrize('option', ['all_addons_included', 'all_bundles_included'])
def test_budget_cannot_be_combined_with_included_options(option):
    with pytest.raises(ValidationError) as exc:
        Voucher.clean_value_and_budget({'budget': Decimal('5.00'), option: True})
    assert 'budget' in exc.value.message_dict


def test_included_options_allowed_without_budget():
    Voucher.clean_value_and_budget({'budget': None, 'all_addons_included': True, 'all_bundles_included': True})


@pytest.mark.parametrize('price_mode', ['set', 'subtract', 'percent'])
def test_price_effect_requires_value(price_mode):
    with pytest.raises(ValidationError) as exc:
        Voucher.clean_value_and_budget({'value': None, 'price_mode': price_mode})
    assert 'value' in exc.value.message_dict


def test_no_price_effect_allows_empty_value():
    Voucher.clean_value_and_budget({'value': None, 'price_mode': 'none'})


def test_price_effect_with_value_is_accepted():
    Voucher.clean_value_and_budget({'value': Decimal('10.00'), 'price_mode': 'set'})
    Voucher.clean_value_and_budget({'value': Decimal('25.00'), 'price_mode': 'percent'})


@pytest.mark.parametrize('option', ['all_addons_included', 'all_bundles_included'])
def test_database_rejects_budget_with_included_options(setup, option):
    event = setup[0]
    with scopes_disabled(), pytest.raises(IntegrityError), transaction.atomic():
        Voucher.objects.create(event=event, code=f'DB-{option}', budget=Decimal('5.00'), **{option: True})


def test_free_addon_stays_free_after_cart_expiry(setup):
    event, ticket, workshop, _ = setup
    with scopes_disabled():
        voucher = event.vouchers.create(code='EXPIRE', product=ticket, all_addons_included=True)
        cp = _add_ticket(event, ticket, voucher)
        cm = CartManager(event=event, cart_id=CART_ID)
        cm.set_addons([{'addon_to': cp.pk, 'product': workshop.pk, 'variation': None}])
        cm.commit()
        CartPosition.objects.filter(cart_id=CART_ID).update(expires=timezone.now() - timedelta(minutes=5))
        cm = CartManager(event=event, cart_id=CART_ID)
        cm.commit()
        addon = cp.addons.get(is_bundled=False)
        assert addon.expires > timezone.now()
        assert addon.price == Decimal('0.00')


def test_expired_repricing_loads_addon_rules_once(setup):
    event, ticket, workshop, _ = setup
    with scopes_disabled():
        workshop2 = Product.objects.create(
            event=event, name='Workshop 2', category=workshop.category, default_price=Decimal('8.00')
        )
        Quota.objects.get(event=event).products.add(workshop2)
        ProductAddOn.objects.filter(base_product=ticket).update(max_count=2)
        cp = _add_ticket(event, ticket)
        cm = CartManager(event=event, cart_id=CART_ID)
        cm.set_addons(
            [
                {'addon_to': cp.pk, 'product': workshop.pk, 'variation': None},
                {'addon_to': cp.pk, 'product': workshop2.pk, 'variation': None},
            ]
        )
        cm.commit()
        CartPosition.objects.filter(cart_id=CART_ID).update(expires=timezone.now() - timedelta(minutes=5))
        cm = CartManager(event=event, cart_id=CART_ID)
        with CaptureQueriesContext(connection) as ctx:
            cm.commit()
        addon_rule_queries = [q for q in ctx.captured_queries if ProductAddOn._meta.db_table in q['sql']]
        assert len(addon_rule_queries) <= 1
        prices = sorted(a.price for a in cp.addons.filter(is_bundled=False))
        assert prices == [Decimal('8.00'), Decimal('12.00')]
