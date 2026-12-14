import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
import stripe
from rest_framework.renderers import JSONRenderer
from rest_framework.test import APIRequestFactory

from eventyay.control.views.organizer_views.organizer_view import setup_intent


VIEW = 'eventyay.control.views.organizer_views.organizer_view'


@pytest.mark.parametrize(
    'payment_method',
    [None, stripe.PaymentMethod.construct_from({'id': 'pm_1', 'card': {'last4': '4242'}}, 'sk_test')],
)
def test_setup_intent_renders_saved_payment_method(payment_method):
    request = APIRequestFactory().get('/')
    request.session = {}
    with (
        # Only the response payload is under test, not who may request it.
        patch.object(setup_intent.cls, 'permission_classes', []),
        patch(f'{VIEW}.get_stripe_customer_id', return_value='cus_1'),
        patch(f'{VIEW}.get_payment_method_info', return_value=payment_method),
        patch(f'{VIEW}.create_setup_intent', return_value='seti_secret'),
        patch(f'{VIEW}.get_stripe_publishable_key', return_value='pk_test'),
    ):
        response = setup_intent(request, organizer='org')

    assert response.status_code == 200
    JSONRenderer().render(response.data)
    expected = None if payment_method is None else {'id': 'pm_1', 'card': {'last4': '4242'}}
    assert response.data['payment_method_info'] == expected


def test_setup_intent_resource_missing_returns_clear_message():
    request = APIRequestFactory().get('/')
    request.session = {}
    missing_err = stripe.error.InvalidRequestError(
        message="No such customer: 'cus_missing'",
        param='customer',
        code='resource_missing',
    )
    with (
        patch.object(setup_intent.cls, 'permission_classes', []),
        patch(f'{VIEW}.get_stripe_customer_id', return_value='cus_missing'),
        patch(f'{VIEW}.get_payment_method_info', return_value=None),
        patch('eventyay.helpers.stripe_utils.get_stripe_secret_key', return_value='sk_test'),
        patch('eventyay.helpers.stripe_utils.stripe.SetupIntent.create', side_effect=missing_err),
    ):
        response = setup_intent(request, organizer='org')

    assert response.status_code == 400
    assert 'contact support' in response.data['error']
    assert 'Invalid request.' not in response.data['error']


def test_billing_js_error_extraction():
    node = shutil.which('node')
    assert node, 'Node.js is required to test billing.js error handling.'

    js_path = Path(__file__).resolve().parents[2] / 'eventyay' / 'static' / 'billing' / 'js' / 'billing.js'
    node_script = r"""
const assert = require('assert');
const { extractBillingErrorMessage } = require(process.argv[1]);

const fallback = 'Fallback error';
assert.strictEqual(
    extractBillingErrorMessage(new Error(JSON.stringify({ error: ['Array error'] })), fallback),
    'Array error'
);
assert.strictEqual(
    extractBillingErrorMessage(new Error(JSON.stringify({ error: 'Plain string error' })), fallback),
    'Plain string error'
);
assert.strictEqual(
    extractBillingErrorMessage(new Error(JSON.stringify({ error: "['List style error']" })), fallback),
    'List style error'
);
assert.strictEqual(
    extractBillingErrorMessage(new Error(JSON.stringify({ error: '["Couldn\'t find customer"]' })), fallback),
    "Couldn't find customer"
);
assert.strictEqual(
    extractBillingErrorMessage(new Error(JSON.stringify({ error: "['Couldn\\'t find customer']" })), fallback),
    "Couldn't find customer"
);
assert.strictEqual(
    extractBillingErrorMessage(new Error(JSON.stringify({ error: '' })), fallback),
    fallback
);
assert.strictEqual(
    extractBillingErrorMessage({}, fallback),
    fallback
);
"""
    subprocess.run([node, '-e', node_script, str(js_path)], check=True)
