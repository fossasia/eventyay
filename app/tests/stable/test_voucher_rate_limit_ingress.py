"""The voucher rate limit behind the nginx config from deployment/nginx/enext-direct."""

import re
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings

from eventyay.base.services.voucher_ratelimit import VOUCHER_FAILURE_LIMIT
from tests.stable.test_voucher_partial_redeem import CartTestMixin


NGINX_CONFIG = Path(__file__).resolve().parents[3] / 'deployment' / 'nginx' / 'enext-direct'


def forwarded_for_values():
    """The X-Forwarded-For value of every proxied location in the nginx config."""
    config = NGINX_CONFIG.read_text(encoding='utf-8')
    values = re.findall(r'^\s*proxy_set_header\s+X-Forwarded-For\s+(\S+);', config, flags=re.MULTILINE)
    assert len(values) == len(re.findall(r'^\s*proxy_pass\s', config, flags=re.MULTILINE))
    return set(values)


def through_nginx(value, client_ip, sent_header):
    """Evaluate the configured value the way nginx does for a direct connection."""
    return value.replace('$proxy_add_x_forwarded_for', f'{sent_header}, {client_ip}').replace('$remote_addr', client_ip)


# The default test settings use a dummy cache that stores nothing; the counter needs a real one.
@override_settings(
    CACHES={**settings.CACHES, 'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}},
    TRUST_X_FORWARDED_FOR=True,
)
class VoucherRateLimitIngressTest(CartTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()

    def redeem(self, value, client_ip, sent_header):
        return self.client.get(
            f'/{self.orga.slug}/{self.event.slug}/redeem/',
            {'voucher': 'WRONG'},
            REMOTE_ADDR='127.0.0.1',
            HTTP_X_FORWARDED_FOR=through_nginx(value, client_ip, sent_header),
        )

    def test_changing_the_sent_header_does_not_reset_the_limit(self):
        for value in forwarded_for_values():
            with self.subTest(value=value):
                cache.clear()
                for i in range(VOUCHER_FAILURE_LIMIT):
                    assert self.redeem(value, '203.0.113.7', f'198.51.100.{i}').status_code == 302
                assert self.redeem(value, '203.0.113.7', '198.51.100.200').status_code == 429

    def test_clients_sending_the_same_header_do_not_share_the_limit(self):
        for value in forwarded_for_values():
            with self.subTest(value=value):
                cache.clear()
                for _ in range(VOUCHER_FAILURE_LIMIT):
                    assert self.redeem(value, '203.0.113.7', '198.51.100.1').status_code == 302
                assert self.redeem(value, '203.0.113.7', '198.51.100.1').status_code == 429
                assert self.redeem(value, '203.0.113.8', '198.51.100.1').status_code == 302
