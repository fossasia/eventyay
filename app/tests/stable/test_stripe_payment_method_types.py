from unittest.mock import patch

import pytest

from eventyay.helpers import stripe_utils


@pytest.mark.parametrize(
    ('api_version', 'expected'),
    [
        ('2024-11-20.acacia', {'payment_method_types': ['card']}),
        ('2026-09-29.endive', {'payment_method_types': ['card']}),
        ('2026-09-30.endive', {}),
        ('2026-11-18.endive', {}),
    ],
)
def test_payment_method_types_params_depends_on_api_version(api_version, expected):
    with patch('stripe.api_version', api_version):
        assert stripe_utils.payment_method_types_params(['card']) == expected


@pytest.mark.parametrize(
    ('api_version', 'sent'),
    [('2024-11-20.acacia', True), ('2026-11-18.endive', False)],
)
def test_create_setup_intent_sends_payment_method_types_only_when_supported(api_version, sent):
    with (
        patch('stripe.api_version', api_version),
        patch.object(stripe_utils, 'get_stripe_secret_key', return_value='sk_test'),
        patch.object(stripe_utils, 'OrganizerBillingModel') as billing,
        patch('stripe.SetupIntent.create') as create,
    ):
        billing.objects.filter.return_value.update.return_value = 1
        create.return_value.id = 'seti_1'
        create.return_value.client_secret = 'secret'
        stripe_utils.create_setup_intent('cus_1')
    kwargs = create.call_args.kwargs
    assert ('payment_method_types' in kwargs) is sent
    assert kwargs['customer'] == 'cus_1'
    assert kwargs['usage'] == 'off_session'
