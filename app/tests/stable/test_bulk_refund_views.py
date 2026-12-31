import re
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django_scopes import scope
from kombu.exceptions import OperationalError as KombuOperationalError

from eventyay.base.models import Event, OrderRefund, OrderRefundBatch, OrderRefundBatchItem, Team
from eventyay.base.services.bulk_refunds import create_bulk_refund_batch, process_bulk_refund_batch
from eventyay.control.views.orders import OrderBulkRefundView
from tests.testutils.bulk_refunds import create_paid_order, create_unpaid_order, enable_refund_methods


pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def site_url(settings):
    settings.SITE_URL = 'https://testserver'


def bulk_url(event):
    return f'/control/event/{event.organizer.slug}/{event.slug}/orders/refunds/bulk/'


def detail_url(event, batch):
    return f'{bulk_url(event)}{batch.pk}/'


def hidden_value(html, name):
    match = re.search(rf'name="{name}" value="([^"]*)"', html)
    assert match is not None, f'{name} missing from the page'
    return match.group(1)


def rendered_order_codes(html):
    return re.findall(r'<input type="hidden" name="order" value="([^"]+)">', html)


def preview(client, event, codes):
    response = client.get(bulk_url(event), {'order': codes})
    assert response.status_code == 200
    return response


def confirm(client, event, codes, **data):
    """Submit the confirmation form exactly as rendered by a fresh preview of ``codes``."""
    html = preview(client, event, codes).content.decode()
    payload = {
        'order': rendered_order_codes(html),
        'idempotency_key': hidden_value(html, 'idempotency_key'),
        'selection_snapshot': hidden_value(html, 'selection_snapshot'),
        'mode': 'full',
        'order_action': 'do_nothing',
        **data,
    }
    return client.post(bulk_url(event), payload), payload


def batches(event):
    with scope(event=event, organizer=event.organizer):
        return list(OrderRefundBatch.objects.filter(event=event))


def test_orders_list_offers_refund_only_for_refundable_orders(organizer_client, event):
    paid = create_paid_order(event, code='PAID01', amount='40.00')
    unpaid = create_unpaid_order(event, code='UNPD01')

    html = organizer_client.get(f'/control/event/{event.organizer.slug}/{event.slug}/orders/').content.decode()
    assert f'value="{paid.code}" data-batch-refund-eligible="true"' in html
    assert f'value="{unpaid.code}" data-batch-refund-eligible="true"' not in html
    assert 'value="refund"' in html

    bulk_action_url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/bulk-action'
    response = organizer_client.post(bulk_action_url, {'action': 'refund', 'order': [paid.code, unpaid.code]})
    assert response.status_code == 302
    assert bulk_url(event) in response['Location']
    assert f'order={paid.code}' in response['Location']

    response = organizer_client.post(bulk_action_url, {'action': 'refund', 'order': [unpaid.code]})
    assert response.status_code == 302
    assert bulk_url(event) not in response['Location']


def test_bulk_preview_excludes_external_refunds(organizer_client, event):
    enable_refund_methods(event, 'manual')
    partial = create_paid_order(event, code='EXT001', amount='10.00')
    full = create_paid_order(event, code='EXT002', amount='10.00')
    with scope(event=event, organizer=event.organizer):
        partial.payments.get().create_external_refund(amount=Decimal('4.00'))
        full.payments.get().create_external_refund(amount=Decimal('10.00'))

    page = preview(organizer_client, event, [partial.code, full.code])
    assert page.context['total_estimated'] == Decimal('6.00')
    assert rendered_order_codes(page.content.decode()) == [partial.code]
    with patch.object(OrderBulkRefundView, 'max_filtered_orders', 1):
        filtered = organizer_client.get(bulk_url(event))
    assert not filtered.context['selection_truncated']
    assert filtered.context['total_estimated'] == Decimal('6.00')
    listing = organizer_client.get(f'/control/event/{event.organizer.slug}/{event.slug}/orders/').content.decode()
    assert f'value="{full.code}" data-batch-refund-eligible="true"' not in listing
    assert f'value="{partial.code}" data-batch-refund-eligible="true"' in listing


def test_form_enforces_refund_settings_and_amount_validation(organizer_client, event):
    order = create_paid_order(event, code='SET001', amount='50.00')
    enable_refund_methods(event)

    assert b'No refund methods are currently enabled' in preview(organizer_client, event, [order.code]).content
    response, _payload = confirm(organizer_client, event, [order.code], refund_method='manual')
    assert response.status_code == 200

    enable_refund_methods(event, 'manual')
    invalid_inputs = [
        # A method disabled in the event settings, e.g. submitted by a forged form.
        {'refund_method': 'giftcard'},
        {'refund_method': 'manual', 'mode': 'percentage', 'percentage': '150'},
        {'refund_method': 'manual', 'mode': 'partial', 'partial_amount': '0'},
    ]
    for data in invalid_inputs:
        response, _payload = confirm(organizer_client, event, [order.code], **data)
        assert response.status_code == 200, data
    assert batches(event) == []


def test_confirming_the_preview_creates_a_batch_and_shows_its_results(organizer_client, event):
    enable_refund_methods(event, 'manual')
    first = create_paid_order(event, code='CONF01', amount='100.00')
    second = create_paid_order(event, code='CONF02', amount='40.00')

    page = preview(organizer_client, event, [first.code, second.code])
    # The estimate is rendered on the server, so it is correct before JavaScript runs.
    assert page.context['total_estimated'] == Decimal('140.00')

    response, _payload = confirm(
        organizer_client,
        event,
        [first.code, second.code],
        mode='percentage',
        percentage='50',
        refund_method='manual',
        manual_state='created',
    )
    assert response.status_code == 302
    (batch,) = batches(event)
    assert response['Location'].endswith(detail_url(event, batch))

    results = organizer_client.get(detail_url(event, batch))
    assert results.status_code == 200
    assert results.context['summary']['pending'] == 2
    assert results.context['summary']['total_pending'] == Decimal('70.00')
    assert results.context['summary']['total_refunded'] == Decimal('0.00')
    assert b'Result at execution' in results.content


def test_confirmation_rejects_a_change_just_before_batch_creation(organizer_client, event):
    enable_refund_methods(event, 'manual')
    order = create_paid_order(event, code='OLD001', amount='50.00')

    def create_after_balance_changes(**kwargs):
        with scope(event=event, organizer=event.organizer):
            order.refunds.create(
                provider='manual', amount=Decimal('10.00'), state=OrderRefund.REFUND_STATE_DONE, source='admin'
            )
        return create_bulk_refund_batch(**kwargs)

    with patch('eventyay.control.views.orders.create_bulk_refund_batch', side_effect=create_after_balance_changes):
        response, _ = confirm(organizer_client, event, [order.code], refund_method='manual')

    assert response.status_code == 200
    assert b'changed since you reviewed them' in response.content
    assert batches(event) == []


def test_confirmation_accepts_unicode_decimal_digits(organizer_client, event):
    enable_refund_methods(event, 'manual')
    order = create_paid_order(event, code='DIGIT1', amount='100.00')

    response, _ = confirm(
        organizer_client, event, [order.code], mode='partial', partial_amount='５０', refund_method='manual',
    )

    assert response.status_code == 302
    with scope(event=event, organizer=event.organizer):
        assert order.refunds.get().amount == Decimal('50.00')


def test_confirmation_requires_an_explicit_order_selection(organizer_client, event):
    enable_refund_methods(event, 'manual')
    create_paid_order(event, code='NOSEL1', amount='50.00')
    html = organizer_client.get(bulk_url(event), {'status': 'p'}).content.decode()

    # Without order codes, a filter query in the URL must not decide which orders are refunded.
    response = organizer_client.post(
        f'{bulk_url(event)}?status=p',
        {
            'idempotency_key': hidden_value(html, 'idempotency_key'),
            'selection_snapshot': hidden_value(html, 'selection_snapshot'),
            'mode': 'full',
            'refund_method': 'manual',
            'order_action': 'do_nothing',
        },
    )

    assert response.status_code == 200
    assert b'Please select at least one order to refund.' in response.content
    assert batches(event) == []


def test_resubmitting_a_confirmation_shows_the_existing_batch(organizer_client, event):
    enable_refund_methods(event, 'manual')
    order = create_paid_order(event, code='RESUB1', amount='30.00')

    first, payload = confirm(organizer_client, event, [order.code], refund_method='manual', manual_state='done')
    # The order is fully refunded now, but the same submission still leads to its batch.
    second = organizer_client.post(bulk_url(event), payload)

    assert first.status_code == second.status_code == 302
    assert first['Location'] == second['Location']
    assert len(batches(event)) == 1


def test_concurrent_confirmation_reuses_batch_after_balance_is_refunded(organizer_client, event):
    enable_refund_methods(event, 'manual')
    order = create_paid_order(event, code='RESUB2', amount='30.00')

    def submit_concurrently(**kwargs):
        create_bulk_refund_batch(**kwargs)
        return create_bulk_refund_batch(**kwargs)

    with patch('eventyay.control.views.orders.create_bulk_refund_batch', side_effect=submit_concurrently):
        response, _ = confirm(organizer_client, event, [order.code], refund_method='manual', manual_state='done')

    assert response.status_code == 302
    batch, = batches(event)
    assert response['Location'] == detail_url(event, batch)
    with scope(event=event, organizer=event.organizer):
        assert order.refunds.count() == 1


def test_results_are_scoped_to_the_event_and_need_change_permission(client, organizer_client, event, organizer, user):
    enable_refund_methods(event, 'manual')
    order = create_paid_order(event, code='PERM01', amount='30.00')
    batch, _created = create_bulk_refund_batch(
        event=event,
        order_codes=[order.code],
        idempotency_key='permissions',
        mode=OrderRefundBatch.MODE_FULL,
        refund_method=OrderRefundBatch.METHOD_MANUAL,
        manual_state='done',
        user=user,
    )

    assert b'PERM01' in organizer_client.get(detail_url(event, batch)).content
    data = organizer_client.get(detail_url(event, batch), {'format': 'json'}).json()
    assert data['status'] == OrderRefundBatch.STATUS_COMPLETED
    assert (data['succeeded'], data['processed_orders'], data['total_orders']) == (1, 1, 1)
    assert organizer_client.get(f'{bulk_url(event)}not-a-valid-uuid/').status_code == 404

    other_event = Event.objects.create(
        organizer=organizer,
        name='Other Event',
        slug='otherevent',
        date_from=event.date_from,
        date_to=event.date_to,
        currency='USD',
        locale='en',
    )
    assert organizer_client.get(detail_url(other_event, batch)).status_code == 404

    readonly_user = get_user_model().objects.create_user(
        email='readonly@example.com', password='password123', fullname='Read Only', locale='en'
    )
    readonly_team = Team.objects.create(
        organizer=organizer, name='Read-only orders', all_events=True, can_view_orders=True, can_change_orders=False
    )
    readonly_team.members.add(readonly_user)
    client.force_login(readonly_user)
    assert client.get(bulk_url(event)).status_code == 403
    assert client.get(detail_url(event, batch)).status_code == 403
    assert client.post(detail_url(event, batch)).status_code == 403


def test_filtered_selection_from_the_refunds_page(organizer_client, event):
    enable_refund_methods(event, 'manual')
    alpha = create_paid_order(event, code='FILT01', amount='35.00', email='alpha@example.com')
    create_paid_order(event, code='FILT02', amount='45.00', email='beta@example.com')
    create_unpaid_order(event, code='FILT03')

    refunds_url = f'/control/event/{event.organizer.slug}/{event.slug}/orders/refunds/'
    assert bulk_url(event).encode() in organizer_client.get(refunds_url).content

    html = organizer_client.get(bulk_url(event), {'query': 'alpha@example.com', 'status': 'p'}).content.decode()
    assert rendered_order_codes(html) == [alpha.code]
    assert 'name="browser_timezone"' in html
    assert 'common/js/timezone.js' in html

    # Invalid filters select nothing rather than falling back to all orders.
    invalid = organizer_client.get(bulk_url(event), {'created_from_0': 'not-a-date', 'created_from_1': '00:00'})
    assert rendered_order_codes(invalid.content.decode()) == []

    response = organizer_client.post(
        bulk_url(event),
        {
            'order': rendered_order_codes(html),
            'idempotency_key': hidden_value(html, 'idempotency_key'),
            'selection_snapshot': hidden_value(html, 'selection_snapshot'),
            'mode': 'full',
            'refund_method': 'manual',
            'order_action': 'do_nothing',
        },
    )
    assert response.status_code == 302
    (batch,) = batches(event)
    with scope(event=event, organizer=event.organizer):
        assert list(batch.items.values_list('order__code', flat=True)) == [alpha.code]
    refunds_page = organizer_client.get(refunds_url).content
    assert b'Recent bulk refund batches' in refunds_page


def test_filtered_selection_warns_when_capped(organizer_client, event):
    enable_refund_methods(event, 'manual')
    create_paid_order(event, code='CAPD01', amount='10.00')
    create_paid_order(event, code='CAPD02', amount='10.00')

    uncapped = organizer_client.get(bulk_url(event)).content.decode()
    assert 'More than' not in uncapped
    assert len(rendered_order_codes(uncapped)) == 2

    with patch.object(OrderBulkRefundView, 'max_filtered_orders', 1):
        capped = organizer_client.get(bulk_url(event)).content.decode()
    assert 'More than 1 order matches these filters. Only the first one is included in this batch.' in capped
    assert len(rendered_order_codes(capped)) == 1


def test_results_page_queues_a_batch_whose_dispatch_failed(organizer_client, event, user):
    enable_refund_methods(event, 'manual')
    order = create_paid_order(event, code='REQ001', amount='30.00')
    with patch.object(process_bulk_refund_batch, 'apply_async', side_effect=KombuOperationalError('broker down')):
        batch, _created = create_bulk_refund_batch(
            event=event,
            order_codes=[order.code],
            idempotency_key='requeue',
            mode=OrderRefundBatch.MODE_FULL,
            refund_method=OrderRefundBatch.METHOD_MANUAL,
            manual_state='done',
            user=user,
        )

    page = organizer_client.get(detail_url(event, batch))
    assert b'Queue batch again' in page.content
    # An unqueued batch would never finish, so the page must not poll for progress.
    assert b'data-bulk-refund-poll-url' not in page.content

    assert organizer_client.post(detail_url(event, batch)).status_code == 302
    batch.refresh_from_db()
    assert batch.status == OrderRefundBatch.STATUS_COMPLETED
    assert b'Queue batch again' not in organizer_client.get(detail_url(event, batch)).content


def test_results_page_resumes_unfinished_orders(organizer_client, event, user):
    enable_refund_methods(event, 'manual')
    settled = create_paid_order(event, code='SETTLE', amount='30.00')
    remaining = create_paid_order(event, code='REMAIN', amount='20.00')
    batch, _ = create_bulk_refund_batch(
        event=event, order_codes=[settled.code, remaining.code], idempotency_key='resume-failed',
        mode=OrderRefundBatch.MODE_FULL, refund_method=OrderRefundBatch.METHOD_MANUAL,
        manual_state='done', user=user, enqueue=False,
    )
    with scope(event=event, organizer=event.organizer):
        refund = settled.refunds.create(
            provider='manual', amount=Decimal('30.00'), state=OrderRefund.REFUND_STATE_DONE, source='admin'
        )
        batch.items.filter(order=settled).update(
            status=OrderRefundBatchItem.STATUS_SUCCEEDED, refund_ids=[refund.pk], refunded_amount=refund.amount,
        )
        batch.status = OrderRefundBatch.STATUS_FAILED
        batch.dispatched_at = batch.created
        batch.save(update_fields=['status', 'dispatched_at'])

    page = organizer_client.get(detail_url(event, batch))
    assert b'Processing was interrupted' in page.content
    assert b'Queue batch again' in page.content
    assert organizer_client.post(detail_url(event, batch)).status_code == 302

    batch.refresh_from_db()
    assert batch.status == OrderRefundBatch.STATUS_COMPLETED
    with scope(event=event, organizer=event.organizer):
        assert settled.refunds.get().pk == refund.pk
        assert remaining.refunds.get().state == OrderRefund.REFUND_STATE_DONE


@pytest.mark.parametrize('deleted_before_start', [True, False])
def test_results_page_counts_deleted_orders(organizer_client, event, user, deleted_before_start):
    enable_refund_methods(event, 'manual')
    kept = create_paid_order(event, code='KEPT01', amount='30.00')
    deleted = create_unpaid_order(event, code='GONE01')
    batch, _created = create_bulk_refund_batch(
        event=event,
        order_codes=[kept.code, deleted.code],
        idempotency_key='deleted-order',
        mode=OrderRefundBatch.MODE_FULL,
        refund_method=OrderRefundBatch.METHOD_MANUAL,
        manual_state='done',
        user=user,
        enqueue=not deleted_before_start,
    )
    with scope(event=event, organizer=event.organizer):
        deleted.delete()
    if deleted_before_start:
        process_bulk_refund_batch(event.pk, str(batch.pk))

    results = organizer_client.get(detail_url(event, batch))
    assert results.context['summary']['deleted'] == 1
    assert b'1 order of this batch has been deleted since' in results.content
    assert organizer_client.get(detail_url(event, batch), {'format': 'json'}).json()['deleted'] == 1



def test_batch_selection_buttons_and_submit_guard():
    node = shutil.which('node')
    assert node, 'Node.js is required to test bulk selection interactions.'
    static = Path(__file__).resolve().parents[2] / 'eventyay/static/pretixcontrol/js'
    script = r"""
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const vm = require('node:vm');

function element(attributes = {}) {
    return {
        getAttribute: (name) => attributes[name] ?? null,
        hasAttribute: (name) => name in attributes,
        setAttribute: (name, value) => { attributes[name] = value; },
        removeAttribute: (name) => { delete attributes[name]; },
    };
}

const paid = element({ 'data-batch-refund-eligible': 'true' });
const awaitingApproval = element({ 'data-batch-eligible': 'true' });
const refund = element({ 'data-batch-eligibility-attr': 'data-batch-refund-eligible' });
const approve = element({ 'data-batch-eligibility-attr': 'data-batch-eligible' });
const checkboxes = [paid, awaitingApproval];
const actions = element({ 'data-batch-disabled-reason-none': 'Select orders.' });
const hint = {};
actions.querySelector = () => hint;

const form = element();
form.querySelector = () => actions;
form.querySelectorAll = () => checkboxes;
let submit;
form.addEventListener = (_, handler) => { submit = handler; };
const chain = {
    filter() { return this; }, find() { return this; },
    prop() { return this; }, toggleClass() { return this; },
    empty() {}, text() {},
};

const source = readFileSync(process.argv[1], 'utf8');
const start = source.indexOf('var update = function()', source.indexOf('var hasPerActionEligibility'));
const end = source.indexOf('$checkboxes.change(update)', start);
assert.ok(start >= 0 && end > start);
const ui = vm.createContext({
    formEl: form, batchActionsEl: actions, actionButtonEls: [refund, approve], hasPerActionEligibility: true,
    $checkboxes: Object.assign(checkboxes, { filter: () => chain }),
    countLabels: chain, $selectAll: chain, $toggle: chain, $batchSelectActions: chain,
});
vm.runInContext(source.slice(start, end), ui);

function canSubmit(submitter) {
    let prevented = false;
    submit({ submitter, preventDefault() { prevented = true; } });
    return !prevented;
}

const selections = [[false, false], [true, false], [true, true], [false, true], [false, false]];
for (const [selectPaid, selectApproval] of selections) {
    paid.checked = selectPaid;
    awaitingApproval.checked = selectApproval;
    ui.update();
    assert.equal(refund.disabled, !selectPaid);
    assert.equal(approve.disabled, !selectApproval);
    assert.equal(canSubmit(refund), selectPaid);
    assert.equal(canSubmit(approve), selectApproval);
}

const preview = vm.createContext({ document: { addEventListener() {} } });
vm.runInContext(readFileSync(process.argv[2], 'utf8'), preview);
assert.equal(preview.parseScaledUnits('５０', 2), 5000n);
assert.equal(preview.parseScaledUnits('٥٠,٢٥', 2), 5025n);
assert.equal(preview.parseScaledUnits('50', 2), 5000n);
"""
    subprocess.run(
        [node, '-e', script, str(static / 'ui/main.js'), str(static / 'bulk-refund.js')],
        check=True, capture_output=True, text=True,
    )
