import shutil
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest
from django.test import override_settings
from django_scopes import scope

from eventyay.base.models import Order
from eventyay.control.forms.orders import OrderRefundForm


GENERIC_ERROR = 'You need to specify an amount for a partial refund.'
INVALID_NUMBER = 'You entered an invalid number.'


@pytest.fixture
def paid_order(event):
    with scope(event=event, organizer=event.organizer):
        order = Order.objects.create(event=event, status=Order.STATUS_PAID, total=10)
        order.payments.create(provider='manual', amount=10, state='confirmed')
        yield order


def _url(order):
    event = order.event
    return f'/control/event/{event.organizer.slug}/{event.slug}/orders/{order.code}/refund'


def _start(client, order, amount):
    return client.post(
        _url(order), {'start-mode': 'partial', 'start-partial_amount': amount, 'start-action': 'do_nothing'}
    )


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize(
    ('amount', 'expected'),
    [
        ('-5', INVALID_NUMBER),
        ('0', INVALID_NUMBER),
        ('10.555', INVALID_NUMBER),
        ('10,555', INVALID_NUMBER),
        ('abc', INVALID_NUMBER),
        ('11.00', 'The refund amount needs to be positive and less than 10.00.'),
    ],
)
def test_invalid_partial_amount_shows_only_its_own_error(organizer_client, paid_order, amount, expected):
    response = _start(organizer_client, paid_order, amount)
    form = response.context['form']
    assert 'pretixcontrol/order/refund_start.html' in [t.name for t in response.templates]
    assert any(expected in e for e in form.errors['partial_amount'])
    assert GENERIC_ERROR not in form.non_field_errors()
    # The inline amount input does not render its own errors, so they must reach the visible banner.
    banner = response.content.decode().split('<div class="alert alert-danger', 1)[1].split('</div>', 1)[0]
    assert expected in banner


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_missing_partial_amount_shows_generic_error(organizer_client, paid_order):
    response = _start(organizer_client, paid_order, '')
    assert GENERIC_ERROR in response.context['form'].non_field_errors()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_partial_amount_uses_german_decimal_comma(organizer_client, paid_order, user):
    user.locale = 'de'
    user.save(update_fields=['locale'])
    response = _start(organizer_client, paid_order, '5,50')
    assert response.context['refund_amount'] == Decimal('5.50')


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_partial_amount_accepts_decimal_comma_in_english_ui(organizer_client, paid_order):
    response = _start(organizer_client, paid_order, '5,50')
    assert response.context['refund_amount'] == Decimal('5.50')


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_method_accepts_decimal_comma_in_english_ui(organizer_client, paid_order):
    url = _url(paid_order)
    data = {'start-mode': 'partial', 'start-partial_amount': '5,50', 'start-action': 'do_nothing'}
    revision = organizer_client.post(url, data).context['refund_revision']
    response = organizer_client.post(
        url, {**data, 'perform': 'on', 'refund_revision': revision, 'refund-manual': '5,50'}
    )
    assert response.status_code == 302
    assert paid_order.refunds.get().amount == Decimal('5.50')


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_zero_decimal_partial_amount_treats_comma_as_ambiguous(organizer_client, paid_order):
    event = paid_order.event
    event.currency = 'JPY'
    event.save(update_fields=['currency'])
    response = _start(organizer_client, paid_order, '5,5')
    assert response.context['form'].errors['partial_amount'] == [INVALID_NUMBER]


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver', USE_THOUSAND_SEPARATOR=False)
@pytest.mark.parametrize(
    ('locale', 'amount', 'expected'),
    [
        ('de', '1,000', None),
        ('en', '1.000', None),
        ('de', '1000,00', Decimal('1000')),
        ('en', '1000.00', Decimal('1000')),
        ('de', '1.000', None),
        ('de', '+1.000', None),
        ('de', '1000.00', Decimal('1000')),
        ('en', '+1000.00', Decimal('1000')),
    ],
)
def test_zero_decimal_partial_amount_does_not_read_thousands_group_as_trailing_zeros(
    organizer_client, paid_order, user, locale, amount, expected
):
    user.locale = locale
    user.save(update_fields=['locale'])
    paid_order.total = Decimal('5000')
    paid_order.save(update_fields=['total'])
    paid_order.payments.update(amount=Decimal('5000'))
    event = paid_order.event
    event.currency = 'JPY'
    event.save(update_fields=['currency'])

    response = _start(organizer_client, paid_order, amount)
    if expected is None:
        assert response.context['form'].has_error('partial_amount', 'max_decimal_places')
    else:
        assert response.context['refund_amount'] == expected


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_zero_decimal_partial_amount(organizer_client, paid_order):
    event = paid_order.event
    event.currency = 'JPY'
    event.save(update_fields=['currency'])

    accepted = _start(organizer_client, paid_order, '5.00')
    assert accepted.context['refund_amount'] == Decimal('5')

    rejected = _start(organizer_client, paid_order, '5.5')
    form = rejected.context['form']
    assert form.errors['partial_amount'] == [INVALID_NUMBER]
    assert GENERIC_ERROR not in form.non_field_errors()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('amount', ['1e28', 'Infinity'])
def test_zero_decimal_partial_amount_rejects_unquantizable_values(organizer_client, paid_order, amount):
    event = paid_order.event
    event.currency = 'JPY'
    event.save(update_fields=['currency'])

    response = _start(organizer_client, paid_order, amount)
    form = response.context['form']
    assert response.status_code == 200
    assert form.errors['partial_amount']
    assert GENERIC_ERROR not in form.non_field_errors()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_zero_decimal_refund_method_rejects_unquantizable_value(organizer_client, paid_order):
    event = paid_order.event
    event.currency = 'JPY'
    event.save(update_fields=['currency'])
    url = _url(paid_order)
    data = {'start-mode': 'full', 'start-action': 'do_nothing'}
    revision = organizer_client.post(url, data).context['refund_revision']

    response = organizer_client.post(
        url, {**data, 'perform': 'on', 'refund_revision': revision, 'refund-manual': '1e28'}
    )
    assert response.status_code == 200
    assert not paid_order.refunds.exists()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('amount', ['abc', '-5', '11.00', '1e28', 'Infinity'])
def test_full_refund_ignores_partial_amount(organizer_client, paid_order, amount):
    response = organizer_client.post(
        _url(paid_order),
        {
            'start-mode': 'full',
            'start-partial_amount': amount,
            'start-action': 'do_nothing',
        },
    )

    assert response.status_code == 200
    assert not response.context['start_form'].errors
    assert response.context['refund_amount'] == Decimal('10.00')


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('mode', ['', 'invalid'])
def test_invalid_mode_does_not_report_partial_amount_error(paid_order, mode):
    form = OrderRefundForm(
        data={'start-mode': mode, 'start-partial_amount': 'not-a-number', 'start-action': 'do_nothing'},
        order=paid_order,
        prefix='start',
    )

    assert not form.is_valid()
    assert 'mode' in form.errors
    assert 'partial_amount' not in form.errors


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_stale_refund_page_reports_changed_history_after_full_refund(organizer_client, paid_order):
    url = _url(paid_order)
    data = {'start-mode': 'full', 'start-action': 'do_nothing', 'start-partial_amount': '10.00'}
    first_tab = organizer_client.post(url, data)
    second_tab = organizer_client.post(url, data)

    organizer_client.post(
        url,
        {**data, 'perform': 'on', 'refund_revision': first_tab.context['refund_revision'], 'refund-manual': '10.00'},
    )
    response = organizer_client.post(
        url,
        {**data, 'perform': 'on', 'refund_revision': second_tab.context['refund_revision'], 'refund-manual': '10.00'},
        follow=True,
    )

    messages = [str(m) for m in response.context['messages']]
    assert 'The refund history changed. Review the current balance before continuing.' in messages
    assert paid_order.refunds.count() == 1

@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_refund_start_module_and_partial_mode_interaction(organizer_client, paid_order):
    response = _start(organizer_client, paid_order, '-5')
    html = response.content.decode()

    assert 'pretixcontrol/js/refund-start.js' in html
    assert 'data-partial-amount-id="id_start-partial_amount"' in html
    assert 'data-mode-name="start-mode"' in html
    assert 'id="id_start-partial_amount"' in html
    assert 'name="start-mode"' in html
    assert 'value="partial"' in html

    node = shutil.which('node')
    assert node, "Node.js is required to test refund-start.js interactions."

    js_path = Path(__file__).resolve().parents[2] / 'eventyay/static/pretixcontrol/js/refund-start.js'

    node_test = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const source = fs.readFileSync(process.argv[1], 'utf8');
const documentListeners = {};
const amountListeners = {};
let selectedMode = 'full';

const fullMode = {
    get checked() {
        return selectedMode === 'full';
    }
};

const partialMode = {
    get checked() {
        return selectedMode === 'partial';
    },
    set checked(value) {
        if (value) selectedMode = 'partial';
    }
};

const partialAmount = {
    addEventListener: (event, callback) => {
        amountListeners[event] = callback;
    },
    dispatchEvent: (event) => {
        amountListeners[event.type]?.(event);
    }
};

const form = {
    dataset: {
        partialAmountId: 'id_start-partial_amount',
        modeName: 'start-mode'
    },
    querySelector: (selector) => {
        assert.strictEqual(selector, 'input[name="start-mode"][value="partial"]');
        return partialMode;
    }
};

const document = {
    addEventListener: (event, callback) => {
        documentListeners[event] = callback;
    },
    querySelector: (selector) => {
        assert.strictEqual(selector, 'form[data-partial-amount-id][data-mode-name]');
        return form;
    },
    getElementById: (id) => {
        assert.strictEqual(id, 'id_start-partial_amount');
        return partialAmount;
    }
};

vm.runInNewContext(source, { document });
documentListeners.DOMContentLoaded();

partialAmount.dispatchEvent({ type: 'focus' });
assert.strictEqual(fullMode.checked, true);
assert.strictEqual(partialMode.checked, false);

partialAmount.dispatchEvent({ type: 'input' });
assert.strictEqual(partialMode.checked, true);
assert.strictEqual(fullMode.checked, false);

console.log('Refund-start interaction tests passed.');
"""
    subprocess.run(
        [node, '-e', node_test, str(js_path)],
        check=True,
        capture_output=True,
        text=True,
    )

