from bs4 import BeautifulSoup
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django_scopes import scopes_disabled

from eventyay.base.models import CartPosition, Voucher
from eventyay.base.services.cart import error_messages
from tests.stable.test_voucher_partial_redeem import CartTestMixin


MAX_LENGTH = Voucher._meta.get_field('code').max_length


class VoucherCodeLengthTest(CartTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.base = f'/{self.orga.slug}/{self.event.slug}/'
        self.too_long = 'X' * (MAX_LENGTH + 1)

    def _error_text(self, response):
        doc = BeautifulSoup(response.content.decode(), 'lxml')
        return ' '.join(alert.get_text() for alert in doc.select('.alert-danger'))

    def _assert_code_never_queried(self, queries, code):
        for query in queries:
            assert code not in query['sql'], query['sql']

    def test_redeem_rejects_oversized_code_without_lookup(self):
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(self.base + 'redeem/', {'voucher': self.too_long}, follow=True)
        assert response.status_code == 200
        assert str(error_messages['voucher_invalid']) in self._error_text(response)
        self._assert_code_never_queried(ctx.captured_queries, self.too_long)

    def test_redeem_accepts_code_at_max_length(self):
        with scopes_disabled():
            voucher = Voucher.objects.create(event=self.event, product=self.ticket, code='A' * MAX_LENGTH)
        response = self.client.get(self.base + 'redeem/', {'voucher': voucher.code})
        assert response.status_code == 200
        assert self._error_text(response) == ''

    def test_redeem_strips_whitespace_before_length_check(self):
        with scopes_disabled():
            voucher = Voucher.objects.create(event=self.event, product=self.ticket, code='B' * MAX_LENGTH)
        response = self.client.get(self.base + 'redeem/', {'voucher': f'  {voucher.code}  '})
        assert response.status_code == 200
        assert self._error_text(response) == ''

    def test_redeem_unknown_short_code_still_reports_invalid(self):
        response = self.client.get(self.base + 'redeem/', {'voucher': 'NOTAREALCODE'}, follow=True)
        assert str(error_messages['voucher_invalid']) in self._error_text(response)

    def test_cart_apply_voucher_rejects_oversized_code_without_lookup(self):
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.post(self.base + 'cart/voucher', {'voucher': self.too_long}, follow=True)
        assert str(error_messages['voucher_invalid']) in self._error_text(response)
        self._assert_code_never_queried(ctx.captured_queries, self.too_long)

    def test_add_to_cart_rejects_oversized_voucher_without_lookup(self):
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.post(
                self.base + 'cart/add',
                {f'item_{self.ticket.id}': '1', '_voucher_code': self.too_long},
                follow=True,
            )
        assert str(error_messages['voucher_invalid']) in self._error_text(response)
        self._assert_code_never_queried(ctx.captured_queries, self.too_long)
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
        response = self.client.get(self.base)
        doc = BeautifulSoup(response.content.decode(), 'lxml')
        field = doc.select_one('input#voucher')
        assert field is not None
        assert field['maxlength'] == str(MAX_LENGTH)
