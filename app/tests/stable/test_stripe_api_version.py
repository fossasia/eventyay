import stripe


def test_stripe_api_version_is_pinned():
    # Literal on purpose: changing the version needs a review of the billing code.
    assert stripe.api_version == '2024-11-20.acacia'
