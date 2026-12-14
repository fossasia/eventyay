import datetime
from datetime import timedelta
from decimal import Decimal
from urllib.parse import parse_qs, quote, urlsplit

from bs4 import BeautifulSoup
from django.test import TestCase
from django.utils.timezone import now
from django_scopes import scopes_disabled

from eventyay.base.models import (
    CartPosition,
    Event,
    Organizer,
    Product,
    ProductCategory,
    ProductVariation,
    Quota,
    Voucher,
)
from eventyay.base.models.product import ProductBundle
from eventyay.base.services.cart import CartManager
from tests.testutils.scope import classscope
from tests.testutils.sessions import get_cart_session_key


class CartTestMixin:
    @scopes_disabled()
    def setUp(self):
        super().setUp()
        self.orga = Organizer.objects.create(name='CCC', slug='ccc')
        self.event = Event.objects.create(
            organizer=self.orga,
            name='30C3',
            slug='30c3',
            date_from=datetime.datetime(now().year + 1, 12, 26, tzinfo=datetime.timezone.utc),
            live=True,
            tickets_published=True,
            currency='EUR',
            plugins='eventyay.plugins.banktransfer',
            sales_channels=['web', 'bar'],
        )
        # Presale cart/widget tests expect guest checkout and stay-on-shop after add-to-cart.
        self.event.settings.set('require_registered_account_for_tickets', False)
        self.event.settings.set('redirect_to_checkout_directly', False)
        self.tr19 = self.event.tax_rules.create(rate=Decimal('19.00'))
        self.category = ProductCategory.objects.create(event=self.event, name='Everything', position=0)
        self.quota_shirts = Quota.objects.create(event=self.event, name='Shirts', size=2)
        self.shirt = Product.objects.create(
            event=self.event,
            name='T-Shirt',
            category=self.category,
            default_price=12,
            tax_rule=self.tr19,
        )
        self.quota_shirts.products.add(self.shirt)
        self.shirt_red = ProductVariation.objects.create(product=self.shirt, default_price=14, value='Red')
        self.shirt_blue = ProductVariation.objects.create(product=self.shirt, value='Blue')
        self.quota_shirts.variations.add(self.shirt_red)
        self.quota_shirts.variations.add(self.shirt_blue)
        self.quota_tickets = Quota.objects.create(event=self.event, name='Tickets', size=5)
        self.ticket = Product.objects.create(
            event=self.event,
            name='Early-bird ticket',
            category=self.category,
            default_price=23,
            tax_rule=self.tr19,
        )
        self.quota_tickets.products.add(self.ticket)

        self.quota_all = Quota.objects.create(event=self.event, name='All', size=None)
        self.quota_all.products.add(self.ticket)
        self.quota_all.products.add(self.shirt)
        self.quota_all.variations.add(self.shirt_blue)
        self.quota_all.variations.add(self.shirt_red)

        self.client.get('/%s/%s/' % (self.orga.slug, self.event.slug))
        self.session_key = get_cart_session_key(self.client, self.event)


class VoucherPartialRedeemTest(CartTestMixin, TestCase):
    def test_voucher_partial_adds_remainder_at_regular_price(self):
        with scopes_disabled():
            self.ticket.default_price = Decimal('20.00')
            self.ticket.save()
            voucher = Voucher.objects.create(
                event=self.event, product=self.ticket, price_mode='set', value=Decimal('10.00'), max_usages=3
            )
        response = self.client.post(
            '/%s/%s/cart/add' % (self.orga.slug, self.event.slug),
            {'item_%d' % self.ticket.id: '5', '_voucher_code': voucher.code},
            follow=True,
        )
        with scopes_disabled():
            positions = CartPosition.objects.filter(cart_id=self.session_key, event=self.event)
            assert positions.count() == 5
            assert positions.filter(voucher=voucher, price=Decimal('10.00')).count() == 3
            assert positions.filter(voucher__isnull=True, price=Decimal('20.00')).count() == 2
            assert sum(positions.values_list('price', flat=True)) == Decimal('70.00')
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        assert 'Voucher applied to 3 tickets. The other 2 tickets were added at regular price.' in doc.select_one('.alert-info').text
        assert not any(alert.get_text(strip=True) for alert in doc.select('.alert-danger'))
        rows = doc.select('.cart .cart-row:not(.total)')
        assert len(rows) == 2
        assert sum('Voucher code used:' in row.text for row in rows) == 1
        assert '70.00' in doc.select_one('.cart .total').text

    def test_voucher_cart_row_readds_with_available_voucher(self):
        with scopes_disabled():
            self.ticket.default_price = Decimal('20.00')
            self.ticket.save()
            voucher = Voucher.objects.create(
                event=self.event, product=self.ticket, price_mode='set', value=Decimal('10.00'), max_usages=3
            )
        base = '/%s/%s/' % (self.orga.slug, self.event.slug)
        self.client.post(base + 'cart/add', {'item_%d' % self.ticket.id: '5', '_voucher_code': voucher.code})
        with scopes_disabled():
            position = CartPosition.objects.filter(cart_id=self.session_key, voucher=voucher).first()
        response = self.client.post(base + 'cart/remove', {'id': position.id}, follow=True)
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        row = next(row for row in doc.select('.cart-row') if voucher.code in row.get_text())
        form = row.select_one('form:has(button[aria-label="Add one more"])')
        data = {i['name']: i.get('value', '') for i in form.select('input[name]')}
        self.client.post(form['action'], data, follow=True)
        with scopes_disabled():
            positions = CartPosition.objects.filter(cart_id=self.session_key, event=self.event)
            assert positions.filter(voucher=voucher, price=Decimal('10.00')).count() == 3
            assert positions.filter(voucher__isnull=True, price=Decimal('20.00')).count() == 2

    def test_cart_row_voucher_limit_and_removal(self):
        with scopes_disabled():
            self.quota_tickets.size = 10
            self.quota_tickets.save()
            self.ticket.default_price = Decimal('20.00')
            self.ticket.save()
            voucher = Voucher.objects.create(
                event=self.event, product=self.ticket, price_mode='set', value=Decimal('10.00'), max_usages=3
            )
        base = '/%s/%s/' % (self.orga.slug, self.event.slug)
        response = self.client.post(
            base + 'cart/add', {'item_%d' % self.ticket.id: '5', '_voucher_code': voucher.code}, follow=True
        )
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        rows = doc.select('.cart-row:not(.total)')
        voucher_row = next(row for row in rows if voucher.code in row.get_text())
        regular_row = next(row for row in rows if voucher.code not in row.get_text())
        voucher_form = voucher_row.select_one('form:has(button[aria-label="Add one more"])')
        regular_form = regular_row.select_one('form:has(button[aria-label="Add one more"])')
        voucher_data = {i['name']: i.get('value', '') for i in voucher_form.select('input[name]')}
        regular_data = {i['name']: i.get('value', '') for i in regular_form.select('input[name]')}
        assert '_voucher_code' not in regular_data
        response = self.client.post(voucher_form['action'], voucher_data, follow=True)
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        assert 'The voucher has no uses left. One ticket was added at regular price.' in doc.select_one('.alert-info').get_text()
        assert not any(alert.get_text(strip=True) for alert in doc.select('.alert-danger'))
        with scopes_disabled():
            positions = CartPosition.objects.filter(cart_id=self.session_key, event=self.event)
            assert positions.filter(voucher=voucher, price=Decimal('10.00')).count() == 3
            assert positions.filter(voucher__isnull=True, price=Decimal('20.00')).count() == 3
            voucher_ids = list(positions.filter(voucher=voucher).values_list('id', flat=True))
        for position_id in voucher_ids:
            self.client.post(base + 'cart/remove', {'id': position_id})
        self.client.post(regular_form['action'], regular_data, follow=True)
        with scopes_disabled():
            positions = CartPosition.objects.filter(cart_id=self.session_key, event=self.event)
            assert positions.filter(voucher=voucher).count() == 0
            assert positions.filter(voucher__isnull=True, price=Decimal('20.00')).count() == 4

    def test_exhausted_voucher_row_respects_regular_sale_constraints(self):
        with scopes_disabled():
            self.ticket.require_voucher = True
            self.ticket.save()
            self.quota_tickets.size = 3
            self.quota_tickets.save()
            voucher = Voucher.objects.create(
                event=self.event, product=self.ticket, price_mode='set', value=Decimal('10.00'), max_usages=3
            )
        base = '/%s/%s/' % (self.orga.slug, self.event.slug)
        response = self.client.post(
            base + 'cart/add', {'item_%d' % self.ticket.id: '3', '_voucher_code': voucher.code}, follow=True
        )
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        row = next(row for row in doc.select('.cart-row') if voucher.code in row.get_text())
        form = row.select_one('form:has(button[aria-label="Add one more"])')
        data = {i['name']: i.get('value', '') for i in form.select('input[name]')}
        for restriction in ('voucher_required', 'sold_out'):
            if restriction == 'sold_out':
                with scopes_disabled():
                    self.ticket.require_voucher = False
                    self.ticket.save()
            response = self.client.post(form['action'], data, follow=True)
            doc = BeautifulSoup(response.rendered_content, 'lxml')
            assert any(alert.get_text(strip=True) for alert in doc.select('.alert-danger'))
            assert not doc.select('.alert-info')
            with scopes_disabled():
                positions = CartPosition.objects.filter(cart_id=self.session_key, event=self.event)
                assert positions.filter(voucher=voucher).count() == 3
                assert not positions.filter(voucher__isnull=True).exists()

    def test_exhausted_voucher_row_ajax_notice(self):
        with scopes_disabled():
            voucher = Voucher.objects.create(
                event=self.event, product=self.ticket, price_mode='set', value=Decimal('10.00'), max_usages=1
            )
        base = '/%s/%s/' % (self.orga.slug, self.event.slug)
        response = self.client.post(
            base + 'cart/add', {'item_%d' % self.ticket.id: '1', '_voucher_code': voucher.code}, follow=True
        )
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        row = next(row for row in doc.select('.cart-row') if voucher.code in row.get_text())
        form = row.select_one('form:has(button[aria-label="Add one more"])')
        data = {i['name']: i.get('value', '') for i in form.select('input[name]')}
        result = self.client.post(form['action'] + '?ajax=1', data).json()
        assert result['success']
        assert result['message'] == 'The voucher has no uses left. One ticket was added at regular price.'
        doc = BeautifulSoup(self.client.get(result['redirect']).rendered_content, 'lxml')
        assert len(doc.select('.alert-info')) == 1
        with scopes_disabled():
            positions = CartPosition.objects.filter(cart_id=self.session_key, event=self.event)
            assert positions.filter(voucher=voucher, price=Decimal('10.00')).count() == 1
            assert positions.filter(voucher__isnull=True, price=Decimal('23.00')).count() == 1

    def test_voucher_partial_remainder_respects_stock(self):
        with scopes_disabled():
            self.quota_tickets.size = 4
            self.quota_tickets.save()
            voucher = Voucher.objects.create(
                event=self.event, product=self.ticket, price_mode='set', value=Decimal('10.00'), max_usages=3
            )
        response = self.client.post(
            '/%s/%s/cart/add' % (self.orga.slug, self.event.slug),
            {'item_%d' % self.ticket.id: '5', '_voucher_code': voucher.code},
            follow=True,
        )
        with scopes_disabled():
            positions = CartPosition.objects.filter(cart_id=self.session_key, event=self.event)
            assert positions.filter(voucher=voucher).count() == 3
            assert positions.filter(voucher__isnull=True).count() == 1
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        assert any(alert.get_text(strip=True) for alert in doc.select('.alert-danger'))
        assert not doc.select('.alert-info')

    def test_voucher_partial_remainder_cannot_bypass_quota(self):
        with scopes_disabled():
            self.quota_tickets.size = 0
            self.quota_tickets.save()
            voucher = Voucher.objects.create(
                event=self.event, product=self.ticket, price_mode='set', value=Decimal('10.00'),
                max_usages=3, allow_ignore_quota=True,
            )
        response = self.client.post(
            '/%s/%s/cart/add' % (self.orga.slug, self.event.slug),
            {'item_%d' % self.ticket.id: '5', '_voucher_code': voucher.code},
            follow=True,
        )
        with scopes_disabled():
            positions = CartPosition.objects.filter(cart_id=self.session_key, event=self.event)
            assert positions.filter(voucher=voucher).count() == 3
            assert not positions.filter(voucher__isnull=True).exists()
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        assert any(alert.get_text(strip=True) for alert in doc.select('.alert-danger'))
        assert not doc.select('.alert-info')

    def test_voucher_partial_remainder_requires_public_purchase(self):
        with scopes_disabled():
            self.ticket.require_voucher = True
            self.ticket.save()
            voucher = Voucher.objects.create(
                event=self.event, product=self.ticket, price_mode='set', value=Decimal('10.00'), max_usages=3
            )
        response = self.client.post(
            '/%s/%s/cart/add' % (self.orga.slug, self.event.slug),
            {'item_%d' % self.ticket.id: '5', '_voucher_code': voucher.code},
            follow=True,
        )
        with scopes_disabled():
            positions = CartPosition.objects.filter(cart_id=self.session_key, event=self.event)
            assert positions.filter(voucher=voucher).count() == 3
            assert not positions.filter(voucher__isnull=True).exists()
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        assert any(alert.get_text(strip=True) for alert in doc.select('.alert-danger'))
        assert not doc.select('.alert-info')

    def test_voucher_partial_redirect_does_not_report_own_cart_locked(self):
        with scopes_disabled():
            voucher = Voucher.objects.create(
                event=self.event, product=self.ticket, price_mode='set', value=Decimal('10.00'), max_usages=3
            )
        redeem_url = '/%s/%s/redeem/?voucher=%s' % (self.orga.slug, self.event.slug, voucher.code)
        response = self.client.post(
            '/%s/%s/cart/add?next=%s' % (self.orga.slug, self.event.slug, quote(redeem_url, safe='')),
            {'item_%d' % self.ticket.id: '5', '_voucher_code': voucher.code},
            follow=True,
        )
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        assert 'Voucher applied to 3 tickets.' in doc.select_one('.alert-info').text
        assert 'currently locked since it is already contained in a cart' not in doc.get_text()

    def test_voucher_partial_keeps_widget_checkout_url(self):
        with scopes_disabled():
            voucher = Voucher.objects.create(
                event=self.event, product=self.ticket, price_mode='set', value=Decimal('10.00'), max_usages=3
            )
        widget_url = f'/{self.orga.slug}/{self.event.slug}/widget/testCart12345678'
        checkout_url = f'{widget_url}/checkout/start'
        response = self.client.post(
            f'{widget_url}/cart/add?iframe=1&ajax=1&next={quote(checkout_url, safe="")}',
            {'item_%d' % self.ticket.id: '5', '_voucher_code': voucher.code},
        )
        data = response.json()
        assert data['success'], data['message']
        location = urlsplit(data['redirect'])
        assert location.path == checkout_url
        params = parse_qs(location.query)
        assert params['require_cookie'] == ['true']
        with scopes_disabled():
            positions = CartPosition.objects.filter(event=self.event, cart_id=params['cart_id'][0])
            assert positions.filter(voucher=voucher, price=Decimal('10.00')).count() == 3
            assert positions.filter(voucher__isnull=True, price=Decimal('23.00')).count() == 2

    def test_voucher_partial_remainder_ajax_notice(self):
        with scopes_disabled():
            voucher = Voucher.objects.create(
                event=self.event, product=self.ticket, price_mode='set', value=Decimal('10.00'), max_usages=3
            )
        response = self.client.post(
            '/%s/%s/cart/add?ajax=1' % (self.orga.slug, self.event.slug),
            {'item_%d' % self.ticket.id: '5', '_voucher_code': voucher.code},
        )
        data = response.json()
        assert data['success']
        assert data['message'] == 'Voucher applied to 3 tickets. The other 2 tickets were added at regular price.'
        doc = BeautifulSoup(self.client.get(data['redirect']).rendered_content, 'lxml')
        assert len(doc.select('.alert-info')) == 1
        assert not doc.select('.alert-success')

    def test_voucher_partial_remainder_hidden_product(self):
        with scopes_disabled():
            self.ticket.hide_without_voucher = True
            self.ticket.save()
            voucher = Voucher.objects.create(
                event=self.event, product=self.ticket, price_mode='set', value=Decimal('10.00'),
                max_usages=3, show_hidden_products=True,
            )
        response = self.client.post(
            '/%s/%s/cart/add' % (self.orga.slug, self.event.slug),
            {'item_%d' % self.ticket.id: '5', '_voucher_code': voucher.code},
            follow=True,
        )
        with scopes_disabled():
            positions = CartPosition.objects.filter(cart_id=self.session_key, event=self.event)
            assert positions.filter(voucher=voucher).count() == 3
            assert not positions.filter(voucher__isnull=True).exists()
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        assert any(alert.get_text(strip=True) for alert in doc.select('.alert-danger'))
        assert not doc.select('.alert-info')

    def test_voucher_multiuse_partially(self):
        with scopes_disabled():
            v = Voucher.objects.create(
                product=self.ticket,
                value=Decimal('12.00'),
                event=self.event,
                max_usages=2,
                redeemed=1,
            )
        response = self.client.post(
            '/%s/%s/cart/add' % (self.orga.slug, self.event.slug),
            {
                'item_%d' % self.ticket.id: '2',
                '_voucher_code': v.code,
            },
            follow=True,
        )
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        assert 'Voucher applied to 1 ticket. The other 1 ticket was added at regular price.' in doc.select_one('.alert-info').text
        with scopes_disabled():
            positions = CartPosition.objects.filter(cart_id=self.session_key, event=self.event)
            assert positions.count() == 2
            assert positions.filter(voucher=v).count() == 1
            assert positions.filter(voucher__isnull=True, price=Decimal('23.00')).count() == 1

    def test_voucher_multiuse_multiprod_partially(self):
        with scopes_disabled():
            v = Voucher.objects.create(
                quota=self.quota_all,
                value=Decimal('12.00'),
                event=self.event,
                max_usages=2,
                redeemed=1,
            )
        response = self.client.post(
            '/%s/%s/cart/add' % (self.orga.slug, self.event.slug),
            {
                'item_%d' % self.ticket.id: '1',
                'variation_%d_%d' % (self.shirt.id, self.shirt_red.id): '1',
                '_voucher_code': v.code,
            },
            follow=True,
        )
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        assert 'Voucher applied to 1 ticket. The other 1 ticket was added at regular price.' in doc.select_one('.alert-info').text
        with scopes_disabled():
            positions = CartPosition.objects.filter(cart_id=self.session_key, event=self.event)
            assert positions.count() == 2
            assert positions.filter(product=self.ticket, voucher=v).count() == 1
            assert positions.filter(product=self.shirt, voucher__isnull=True, price=Decimal('14.00')).count() == 1

    def test_voucher_multiuse_multiprod_remaining_count(self):
        with scopes_disabled():
            self.quota_shirts.size = 3
            self.quota_shirts.save()
            v = Voucher.objects.create(event=self.event, quota=self.quota_all, max_usages=3)
        response = self.client.post(
            '/%s/%s/cart/add' % (self.orga.slug, self.event.slug),
            {
                'item_%d' % self.ticket.id: '1',
                'variation_%d_%d' % (self.shirt.id, self.shirt_red.id): '3',
                '_voucher_code': v.code,
            },
            follow=True,
        )
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        assert 'Voucher applied to 3 tickets. The other 1 ticket was added at regular price.' in doc.select_one('.alert-info').text
        with scopes_disabled():
            positions = CartPosition.objects.filter(cart_id=self.session_key, event=self.event)
            assert positions.count() == 4
            assert positions.filter(product=self.ticket, voucher=v).count() == 1
            assert positions.filter(product=self.shirt, voucher=v).count() == 2
            assert positions.filter(product=self.shirt, voucher__isnull=True, price=Decimal('14.00')).count() == 1

    def test_voucher_multiuse_multiprod_exhausted_after_add(self):
        with scopes_disabled():
            v = Voucher.objects.create(event=self.event, quota=self.quota_all, max_usages=2)
        response = self.client.post(
            '/%s/%s/cart/add' % (self.orga.slug, self.event.slug),
            {
                'item_%d' % self.ticket.id: '2',
                'variation_%d_%d' % (self.shirt.id, self.shirt_red.id): '1',
                '_voucher_code': v.code,
            },
            follow=True,
        )
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        assert 'Voucher applied to 2 tickets. The other 1 ticket was added at regular price.' in doc.select_one('.alert-info').text
        with scopes_disabled():
            positions = CartPosition.objects.filter(cart_id=self.session_key, event=self.event)
            assert positions.count() == 3
            assert positions.filter(product=self.ticket, voucher=v).count() == 2
            assert positions.filter(product=self.shirt, voucher__isnull=True, price=Decimal('14.00')).count() == 1

    def test_voucher_multiuse_multiprod_remaining_count_after_renewal(self):
        with scopes_disabled():
            self.quota_shirts.size = 3
            self.quota_shirts.save()
            v = Voucher.objects.create(event=self.event, quota=self.quota_all, max_usages=4)
            cp = CartPosition.objects.create(
                expires=now() - timedelta(minutes=10),
                product=self.ticket,
                voucher=v,
                price=Decimal('23.00'),
                event=self.event,
                cart_id=self.session_key,
            )
        response = self.client.post(
            '/%s/%s/cart/add' % (self.orga.slug, self.event.slug),
            {
                'item_%d' % self.ticket.id: '1',
                'variation_%d_%d' % (self.shirt.id, self.shirt_red.id): '3',
                '_voucher_code': v.code,
            },
            follow=True,
        )
        doc = BeautifulSoup(response.rendered_content, 'lxml')
        assert 'Voucher applied to 3 tickets. The other 1 ticket was added at regular price.' in doc.select_one('.alert-info').text
        with scopes_disabled():
            cp.refresh_from_db()
            assert cp.expires > now()
            positions = CartPosition.objects.filter(cart_id=self.session_key, event=self.event)
            assert positions.count() == 5
            assert positions.filter(product=self.ticket, voucher=v).count() == 2
            assert positions.filter(product=self.shirt, voucher=v).count() == 2
            assert positions.filter(product=self.shirt, voucher__isnull=True, price=Decimal('14.00')).count() == 1


class VoucherPartialRedeemBundleTest(CartTestMixin, TestCase):
    @scopes_disabled()
    def setUp(self):
        super().setUp()
        self.trans = Product.objects.create(
            event=self.event,
            name='Public Transport Ticket',
            default_price=2.50,
            require_bundling=True,
        )
        self.transquota = Quota.objects.create(event=self.event, name='Transport', size=5)
        self.transquota.products.add(self.trans)
        self.bundle1 = ProductBundle.objects.create(
            base_product=self.ticket,
            bundled_product=self.trans,
            designated_price=1.5,
            count=1,
        )
        self.cm = CartManager(event=self.event, cart_id=self.session_key)

    @classscope(attr='orga')
    def test_partial_voucher_preserves_regular_bundle_price(self):
        voucher = self.event.vouchers.create(
            code='partial', product=self.ticket, price_mode='set', value=Decimal('10.00'),
            max_usages=1, all_bundles_included=True,
        )
        self.cm.add_new_products([{'product': self.ticket.pk, 'variation': None, 'voucher': voucher.code, 'count': 2}])
        self.cm.commit()
        discounted = CartPosition.objects.get(addon_to__isnull=True, voucher=voucher)
        regular = CartPosition.objects.get(addon_to__isnull=True, voucher__isnull=True)
        assert discounted.price == Decimal('10.00')
        assert discounted.addons.get().price == Decimal('0.00')
        assert regular.price == Decimal('21.50')
        assert regular.addons.get().price == Decimal('1.50')
