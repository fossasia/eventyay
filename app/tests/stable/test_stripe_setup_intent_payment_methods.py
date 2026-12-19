from unittest.mock import patch

from eventyay.helpers import stripe_utils


def test_create_setup_intent_allows_cards_only():
    with (
        patch.object(stripe_utils, 'get_stripe_secret_key', return_value='sk_test'),
        patch.object(stripe_utils, 'OrganizerBillingModel') as billing,
        patch('stripe.SetupIntent.create') as create,
    ):
        billing.objects.filter.return_value.update.return_value = 1
        create.return_value.id = 'seti_1'
        create.return_value.client_secret = 'secret'
        stripe_utils.create_setup_intent('cus_1')

    create.assert_called_once_with(customer='cus_1', usage='off_session', allowed_payment_method_types=['card'])
