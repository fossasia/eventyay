from bs4 import BeautifulSoup
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django_scopes import scopes_disabled

from eventyay.base.models import CartPosition, Voucher
from eventyay.base.services.cart import error_messages
from tests.stable.test_voucher_partial_redeem import CartTestMixin


MAX_LENGTH = Voucher._meta.get_field('code').max_length
TOO_LONG = 'X' * (MAX_LENGTH + 1)


def error_text(response):
    doc = BeautifulSoup(response.content.decode(), 'lxml')
    return ' '.join(alert.get_text() for alert in doc.select('.alert-danger'))


def assert_no_code_lookup(queries):
    # Catches any voucher or gift card lookup, including one with truncated input.
    for query in queries:
        sql = query['sql']
        assert TOO_LONG[:20] not in sql, sql
        assert 'UPPER("base_voucher"."code"' not in sql, sql
        assert 'UPPER("base_giftcard"."secret"' not in sql, sql


class VoucherCodeLengthTest(CartTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.base = f'/{self.orga.slug}/{self.event.slug}/'

    def request_without_lookup(self, method, url, data):
        with CaptureQueriesContext(connection) as ctx:
            response = getattr(self.client, method)(url, data)
        assert_no_code_lookup(ctx.captured_queries)
        assert response.status_code == 302
        return self.client.get(response['Location'])

    def test_redeem_rejects_oversized_code_without_lookup(self):
        response = self.request_without_lookup('get', self.base + 'redeem/', {'voucher': TOO_LONG})
        assert str(error_messages['voucher_invalid']) in error_text(response)

    def test_redeem_rejects_whitespace_padded_unknown_code_without_raw_lookup(self):
        padded = 'NOTAREALCODE' + ' ' * (MAX_LENGTH * 4)
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(self.base + 'redeem/', {'voucher': padded}, follow=True)
        assert str(error_messages['voucher_invalid']) in error_text(response)
        # The gift card fallback must use the stripped code, not the padded raw value.
        for query in ctx.captured_queries:
            assert padded not in query['sql'], query['sql']

    def test_redeem_accepts_code_at_max_length(self):
        with scopes_disabled():
            voucher = Voucher.objects.create(event=self.event, product=self.ticket, code='A' * MAX_LENGTH)
        response = self.client.get(self.base + 'redeem/', {'voucher': voucher.code})
        assert response.status_code == 200
        assert error_text(response) == ''

    def test_redeem_strips_whitespace_before_length_check(self):
        with scopes_disabled():
            voucher = Voucher.objects.create(event=self.event, product=self.ticket, code='B' * MAX_LENGTH)
        response = self.client.get(self.base + 'redeem/', {'voucher': f'  {voucher.code}  '})
        assert response.status_code == 200
        assert error_text(response) == ''

    def test_redeem_unknown_short_code_still_reports_invalid(self):
        response = self.client.get(self.base + 'redeem/', {'voucher': 'NOTAREALCODE'}, follow=True)
        assert str(error_messages['voucher_invalid']) in error_text(response)

    def test_cart_apply_voucher_rejects_oversized_code_without_lookup(self):
        response = self.request_without_lookup('post', self.base + 'cart/voucher', {'voucher': TOO_LONG})
        assert str(error_messages['voucher_invalid']) in error_text(response)

    def test_add_to_cart_rejects_oversized_voucher_without_lookup(self):
        response = self.request_without_lookup(
            'post',
            self.base + 'cart/add',
            {f'item_{self.ticket.id}': '1', '_voucher_code': TOO_LONG},
        )
        assert str(error_messages['voucher_invalid']) in error_text(response)
        with scopes_disabled():
            assert not CartPosition.objects.filter(event=self.event).exists()

    def test_add_to_cart_with_max_length_voucher_still_works(self):
        with scopes_disabled():
            voucher = Voucher.objects.create(event=self.event, product=self.ticket, code='C' * MAX_LENGTH)
        self.client.post(
            self.base + 'cart/add',
            {f'item_{self.ticket.id}': '1', '_voucher_code': voucher.code},
            follow=True,
        )
        with scopes_disabled():
            assert CartPosition.objects.filter(event=self.event, voucher=voucher).count() == 1

    def test_voucher_inputs_limit_length(self):
        with scopes_disabled():
            # The voucher field is only shown once the event has a voucher.
            Voucher.objects.create(event=self.event, product=self.ticket)
        # setUp already rendered the page, which caches "no vouchers" for this event.
        self.event.cache.clear()
        response = self.client.get(self.base)
        doc = BeautifulSoup(response.content.decode(), 'lxml')
        field = doc.select_one('input#voucher')
        assert field is not None
        assert field['maxlength'] == str(MAX_LENGTH)

    def test_widget_product_list_rejects_oversized_code_without_lookup(self):
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(self.base + 'widget/product_list', {'voucher': TOO_LONG})
        assert response.status_code == 200
        assert response.json()['error'] == str(error_messages['voucher_invalid'])
        assert_no_code_lookup(ctx.captured_queries)

    def make_series_with_hidden_date(self):
        # A sold-out date is hidden from the list unless a valid voucher is given.
        with scopes_disabled():
            self.event.has_subevents = True
            self.event.save()
            subevent = self.event.subevents.create(
                name='Sold-out date',
                active=True,
                date_from=self.event.date_from,
            )
            quota = self.event.quotas.create(name='Sold out', size=0, subevent=subevent)
            quota.products.add(self.ticket)
        self.event.settings.event_list_type = 'list'
        self.event.settings.event_list_available_only = True
        self.event.cache.clear()
        return subevent

    def test_multi_date_index_rejects_oversized_code_without_lookup(self):
        subevent = self.make_series_with_hidden_date()
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(self.base, {'voucher': TOO_LONG})
        assert response.status_code == 200
        assert_no_code_lookup(ctx.captured_queries)
        assert subevent not in response.context['subevent_list']

    def test_multi_date_index_keeps_voucher_aware_list_at_max_length(self):
        subevent = self.make_series_with_hidden_date()
        with scopes_disabled():
            voucher = Voucher.objects.create(event=self.event, code='E' * MAX_LENGTH)
        response = self.client.get(self.base, {'voucher': voucher.code})
        assert response.status_code == 200
        assert subevent in response.context['subevent_list']
        # The date links to the redeem page with the voucher and the date preselected.
        doc = BeautifulSoup(response.content.decode(), 'lxml')
        links = [a['href'] for a in doc.select('a[href*="/redeem"]')]
        assert any(f'voucher={voucher.code}' in href and f'subevent={subevent.pk}' in href for href in links), links

    def test_widget_product_list_accepts_code_at_max_length(self):
        with scopes_disabled():
            voucher = Voucher.objects.create(event=self.event, product=self.ticket, code='D' * MAX_LENGTH)
        response = self.client.get(self.base + 'widget/product_list', {'voucher': voucher.code})
        assert response.status_code == 200
        assert not response.json().get('error')
