import json

import pytest
from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django_scopes import scopes_disabled

from eventyay.base.models import CartPosition, Voucher
from eventyay.base.services.cart import VoucherNotFound, apply_voucher
from eventyay.base.services.voucher_ratelimit import VOUCHER_FAILURE_LIMIT, VOUCHER_FAILURE_WINDOW
from tests.stable.test_voucher_partial_redeem import CartTestMixin


def assert_rate_limited(response):
    assert response.status_code == 429
    assert response['Retry-After'] == str(VOUCHER_FAILURE_WINDOW)


def assert_no_voucher_lookup(queries):
    for query in queries:
        assert 'UPPER("base_voucher"."code"' not in query['sql'], query['sql']
        assert 'UPPER("base_giftcard"."secret"' not in query['sql'], query['sql']


# The default test settings use a dummy cache that stores nothing; the counter needs a real one.
@override_settings(CACHES={**settings.CACHES, 'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})
class VoucherRateLimitTest(CartTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        # The rate limit lives in the shared cache; start every test with a clean counter.
        cache.clear()
        self.base = f'/{self.orga.slug}/{self.event.slug}/'

    def redeem(self, code, **extra):
        return self.client.get(self.base + 'redeem/', {'voucher': code}, **extra)

    def fail_redeem(self, times):
        for i in range(times):
            response = self.redeem(f'WRONG{i}')
            assert response.status_code == 302

    def test_redeem_blocks_eleventh_failed_attempt(self):
        self.fail_redeem(VOUCHER_FAILURE_LIMIT)
        with CaptureQueriesContext(connection) as ctx:
            response = self.redeem('WRONG-AGAIN')
        assert_rate_limited(response)
        assert_no_voucher_lookup(ctx.captured_queries)

    def test_redeem_allows_tenth_failed_attempt(self):
        self.fail_redeem(VOUCHER_FAILURE_LIMIT - 1)
        assert self.redeem('WRONG-TENTH').status_code == 302

    def test_blocked_client_cannot_redeem_valid_voucher(self):
        with scopes_disabled():
            voucher = Voucher.objects.create(event=self.event, product=self.ticket, code='VALIDCODE')
        self.fail_redeem(VOUCHER_FAILURE_LIMIT)
        assert_rate_limited(self.redeem(voucher.code))

    def test_successful_redemptions_are_not_counted(self):
        with scopes_disabled():
            voucher = Voucher.objects.create(event=self.event, product=self.ticket, code='VALIDCODE')
        for _ in range(VOUCHER_FAILURE_LIMIT * 2):
            assert self.redeem(voucher.code).status_code == 200
        self.fail_redeem(VOUCHER_FAILURE_LIMIT - 1)
        assert self.redeem(voucher.code).status_code == 200

    def test_gift_card_lookups_count_as_failures(self):
        with scopes_disabled():
            gift_card = self.orga.issued_gift_cards.create(secret='GIFTCARD1', currency='EUR')
        for _ in range(VOUCHER_FAILURE_LIMIT):
            assert self.redeem(gift_card.secret).status_code == 302
        assert_rate_limited(self.redeem(gift_card.secret))

    def test_oversized_codes_count_as_failures(self):
        too_long = 'X' * 300
        for _ in range(VOUCHER_FAILURE_LIMIT):
            assert self.redeem(too_long).status_code == 302
        assert_rate_limited(self.redeem(too_long))

    def test_limit_is_per_client_ip(self):
        self.fail_redeem(VOUCHER_FAILURE_LIMIT)
        assert_rate_limited(self.redeem('WRONG-AGAIN'))
        assert self.redeem('WRONG-AGAIN', REMOTE_ADDR='203.0.113.7').status_code == 302

    def test_limit_is_per_event(self):
        self.fail_redeem(VOUCHER_FAILURE_LIMIT)
        with scopes_disabled():
            other = self.event.__class__.objects.create(
                organizer=self.orga,
                name='Other',
                slug='other',
                date_from=self.event.date_from,
                live=True,
                tickets_published=True,
            )
        response = self.client.get(f'/{self.orga.slug}/{other.slug}/redeem/', {'voucher': 'WRONG-AGAIN'})
        # A redirect back to the event page with the "not known" message, not a 429.
        assert response.status_code == 302

    def test_cart_apply_voucher_blocks_eleventh_failed_attempt(self):
        for i in range(VOUCHER_FAILURE_LIMIT):
            response = self.client.post(self.base + 'cart/voucher', {'voucher': f'WRONG{i}'})
            assert response.status_code == 302
        response = self.client.post(self.base + 'cart/voucher', {'voucher': 'WRONG-AGAIN'})
        assert_rate_limited(response)

    def test_cart_apply_voucher_ajax_returns_json_429(self):
        self.fail_redeem(VOUCHER_FAILURE_LIMIT)
        response = self.client.post(self.base + 'cart/voucher?ajax=1', {'voucher': 'WRONG-AGAIN'})
        assert_rate_limited(response)
        assert response.json()['success'] is False

    def test_add_to_cart_with_unknown_voucher_counts_and_blocks(self):
        for i in range(VOUCHER_FAILURE_LIMIT):
            response = self.client.post(
                self.base + 'cart/add',
                {f'item_{self.ticket.id}': '1', '_voucher_code': f'WRONG{i}'},
            )
            assert response.status_code == 302
        response = self.client.post(
            self.base + 'cart/add',
            {f'item_{self.ticket.id}': '1', '_voucher_code': 'WRONG-AGAIN'},
        )
        assert_rate_limited(response)
        with scopes_disabled():
            assert not CartPosition.objects.filter(event=self.event).exists()

    def test_blocked_client_can_still_add_to_cart_without_voucher(self):
        self.fail_redeem(VOUCHER_FAILURE_LIMIT)
        self.client.post(self.base + 'cart/add', {f'item_{self.ticket.id}': '1'}, follow=True)
        with scopes_disabled():
            assert CartPosition.objects.filter(event=self.event, product=self.ticket).count() == 1

    def test_add_to_cart_with_valid_voucher_is_not_counted(self):
        with scopes_disabled():
            voucher = Voucher.objects.create(event=self.event, product=self.ticket, code='VALIDCODE', max_usages=100)
            self.quota_tickets.size = 100
            self.quota_tickets.save()
        attempts = VOUCHER_FAILURE_LIMIT + 1
        for _ in range(attempts):
            # A new session (same IP) per request keeps each cart under the per-order item limit.
            self.client = self.client_class()
            response = self.client.post(
                self.base + 'cart/add',
                {f'item_{self.ticket.id}': '1', '_voucher_code': voucher.code},
            )
            assert response.status_code == 302
        with scopes_disabled():
            # Every request succeeded, including the ones past the failure limit.
            assert CartPosition.objects.filter(event=self.event, voucher=voucher).count() == attempts

    def test_add_to_cart_blocks_voucher_in_raw_products(self):
        self.fail_redeem(VOUCHER_FAILURE_LIMIT)
        raw = json.dumps([{'product': self.ticket.id, 'variation': None, 'count': 1, 'voucher': 'WRONG-AGAIN'}])
        response = self.client.post(self.base + 'cart/add', {'raw': raw})
        assert_rate_limited(response)
        with scopes_disabled():
            assert not CartPosition.objects.filter(event=self.event).exists()

    def test_cart_task_records_failure_without_result_poll(self):
        # With a real worker the view may return before the task fails; the task records the failure itself.
        key = 'voucher_failures:test-key'
        for _ in range(VOUCHER_FAILURE_LIMIT):
            with pytest.raises(VoucherNotFound):
                apply_voucher.apply(
                    args=(self.event.pk, 'WRONG', 'cart-id'),
                    kwargs={'voucher_failure_key': key},
                    throw=True,
                )
        assert cache.get(key) == VOUCHER_FAILURE_LIMIT
