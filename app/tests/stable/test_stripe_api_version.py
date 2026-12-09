import stripe

from eventyay.base.apps import STRIPE_API_VERSION


def test_stripe_api_version_is_pinned():
    assert stripe.api_version == STRIPE_API_VERSION
