import csv
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import Mock, patch

import pytest
from dateutil.relativedelta import relativedelta
from django.db.models.signals import post_init
from django.test import Client
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import (
    BillingInvoice,
    Event,
    LogEntry,
    Order,
    OrderPosition,
    Organizer,
    OrganizerBillingModel,
    Product,
)
from eventyay.base.models.auth import StaffSession
from eventyay.eventyay_common import tasks
from eventyay.helpers import stripe_utils


@pytest.fixture
def sales_admin(staff_client, staff_user):
    StaffSession.objects.create(user=staff_user, session_key=staff_client.session.session_key, comment='Sales')
    return staff_client


@pytest.fixture
def invoice(event):
    with scope(event=event, organizer=event.organizer):
        OrganizerBillingModel.objects.create(organizer=event.organizer, primary_contact_email='billing@example.org')
        return BillingInvoice.objects.create(
            event=event,
            organizer=event.organizer,
            currency='USD',
            amount=Decimal('200.00'),
            ticket_fee=Decimal('10.00'),
            final_ticket_fee=Decimal('8.00'),
            stripe_payment_intent_id='pi_private',
        )


def payment_url(invoice):
    return reverse('eventyay_admin:admin.sales.payment', kwargs={'event_id': invoice.event_id, 'pk': invoice.pk})


def export(client, url, **filters):
    response = client.get(url, {**filters, 'export': 'csv'})
    assert response.status_code == 200
    assert response['Content-Type'].startswith('text/csv')
    assert 'attachment' in response['Content-Disposition']
    assert 'no-store' in response['Cache-Control']
    return list(csv.reader(StringIO(response.content.decode())))


def test_admin_counts_only_paid_admissions_without_duplicating_revenue(sales_admin, event):
    with scope(event=event, organizer=event.organizer):
        ticket = Product.objects.create(event=event, name='Admission', default_price=10, admission=True)
        shirt = Product.objects.create(event=event, name='Shirt', default_price=5, admission=False)
        paid = Order.objects.create(event=event, status=Order.STATUS_PAID, total=25)
        for index, product in enumerate([ticket, ticket, shirt, ticket], start=1):
            OrderPosition.objects.create(
                order=paid, product=product, price=product.default_price, positionid=index, canceled=index == 4
            )
        for status, testmode in [
            (Order.STATUS_PENDING, False),
            (Order.STATUS_PAID, True),
            (Order.STATUS_CANCELED, False),
        ]:
            order = Order.objects.create(event=event, status=status, total=10, testmode=testmode)
            OrderPosition.objects.create(order=order, product=ticket, price=10)

    other = Organizer.objects.create(name='Other organizer', slug='other')
    Event.objects.create(
        organizer=other,
        slug='past',
        name='=Past',
        date_from=now() - timedelta(days=2),
        date_to=now() - timedelta(days=1),
        currency='EUR',
    )
    url = reverse('eventyay_admin:admin.sales')
    response = sales_admin.get(url, {'sort': '-tickets', 'page_size': 1})
    assert response.status_code == 200
    assert reverse('eventyay_admin:admin.sales.invoices') in response.content.decode()
    assert response.context['object_list'][0].tickets_sold == 2
    assert response.context['object_list'][0].revenue == Decimal('25.00')

    header, first, second = export(sales_admin, url, sort='revenue', page_size=1)
    assert header[2:4] == ['Tickets sold', 'Revenue']
    assert first[0] == "'=Past"
    assert first[2:4] == ['0', '0.00']
    assert first[-2:] == ['Completed', 'EUR']
    assert second[:4] == ['Test Event', 'Test Organizer', '2', '25.00']
    assert second[-2:] == ['Active', 'USD']
    assert export(sales_admin, url, query='test org', status='active')[1:] == [second]
    assert export(sales_admin, url, query='test org', status='completed')[1:] == []


def test_sales_table_and_export_use_the_ticketing_date(sales_admin, event):
    with scope(event=event, organizer=event.organizer):
        event.settings.timezone = 'Asia/Tokyo'
        event.date_from = datetime(2026, 12, 30, 15, 30, tzinfo=UTC)
        event.save(update_fields=['date_from'])
    url = reverse('eventyay_admin:admin.sales')
    response = sales_admin.get(url)
    assert response.context['object_list'][0].sales_date.isoformat() == '2026-12-31'
    assert export(sales_admin, url)[1][4] == '2026-12-31'


def test_admin_filters_and_exports_invoice_fees_and_opens_payment(sales_admin, invoice):
    url = reverse('eventyay_admin:admin.sales.invoices')
    with scope(event=invoice.event, organizer=invoice.organizer):
        BillingInvoice.objects.filter(pk=invoice.pk).update(created_at=datetime(2024, 1, 31, tzinfo=UTC))
        other = BillingInvoice.objects.create(
            event=invoice.event,
            organizer=invoice.organizer,
            currency='USD',
            amount=500,
            ticket_fee=20,
            final_ticket_fee=20,
            status=BillingInvoice.STATUS_PAID,
            payment_method='stripe',
            paid_datetime=now(),
        )

    response = sales_admin.get(url, {'sort': '-amount'})
    assert response.status_code == 200
    assert [row.pk for row in response.context['object_list']] == [other.pk, invoice.pk]
    assert payment_url(invoice) in response.content.decode()
    assert b'pi_private' not in response.content
    assert b'Payment details are unavailable' in sales_admin.get(payment_url(invoice)).content
    assert b'<dt>Payment method</dt><dd>stripe</dd>' in sales_admin.get(payment_url(other)).content
    assert b'pi_private' not in sales_admin.get(payment_url(invoice)).content

    header, row = export(sales_admin, url, query='Test Event', status=BillingInvoice.STATUS_DUE)
    assert header[0] == 'Invoice number'
    assert row[:2] == [str(invoice.pk), 'Test Event']
    assert row[2:4] == ['2024-01-31', '2024-02-29']
    assert row[4:] == ['8.00', 'billing@example.org', 'Due', 'USD']
    assert export(sales_admin, url, query=f'#{other.pk}', status=BillingInvoice.STATUS_PAID)[1][0] == str(other.pk)


def test_admin_changes_invoice_status_with_audit_and_conflict_protection(sales_admin, staff_user, invoice):
    url = payment_url(invoice)
    previous = invoice.status
    for status, _label in BillingInvoice.MANUAL_STATUSES:
        response = sales_admin.post(url, {'previous_status': previous, 'status': status})
        assert response.status_code == 302
        assert response.url == reverse('eventyay_admin:admin.sales.invoices')
        with scope(event=invoice.event, organizer=invoice.organizer):
            invoice.refresh_from_db()
            assert invoice.status == status
            assert invoice.updated_by == str(staff_user.pk)
            log = LogEntry.objects.filter(
                event=invoice.event, action_type='eventyay.billing.invoice.status.changed', user=staff_user
            ).first()
            assert log.object_id == invoice.pk
            assert log.json_data == {'previous_status': previous, 'status': status}
            if status == BillingInvoice.STATUS_DUE:
                assert invoice.organizer.has_unpaid_invoice()
                assert invoice.status != BillingInvoice.STATUS_PENDING
        previous = status

    assert sales_admin.post(url, {'previous_status': previous, 'status': 'invalid'}).status_code == 400
    sales_admin.post(url, {'previous_status': BillingInvoice.STATUS_PAID, 'status': BillingInvoice.STATUS_DUE})
    with scope(event=invoice.event, organizer=invoice.organizer):
        invoice.refresh_from_db()
        assert invoice.status == BillingInvoice.STATUS_RESOLVED
        assert invoice.paid_datetime is None
        assert invoice.stripe_payment_intent_id == 'pi_private'


def test_organizer_cannot_read_export_or_change_platform_sales(organizer_client, invoice):
    for name in ['admin.sales', 'admin.sales.invoices']:
        url = reverse(f'eventyay_admin:{name}')
        assert organizer_client.get(url).status_code == 403
        assert organizer_client.get(url, {'export': 'csv'}).status_code == 403
    url = payment_url(invoice)
    assert organizer_client.get(url).status_code == 403
    data = {'previous_status': invoice.status, 'status': BillingInvoice.STATUS_PAID}
    assert organizer_client.post(url, data).status_code == 403
    with scope(event=invoice.event, organizer=invoice.organizer):
        invoice.refresh_from_db()
        assert invoice.status == BillingInvoice.STATUS_PENDING


def test_staff_without_active_session_must_reauthenticate(staff_client, invoice):
    response = staff_client.get(payment_url(invoice))
    assert response.status_code == 302
    assert response.url.startswith(reverse('control:user.sudo'))


def test_invoice_update_requires_csrf(sales_admin, invoice):
    client = Client(enforce_csrf_checks=True)
    client.cookies.update(sales_admin.cookies)
    data = {'previous_status': invoice.status, 'status': BillingInvoice.STATUS_PAID}
    assert client.post(payment_url(invoice), data).status_code == 403


def test_saving_due_without_a_change_preserves_pending_collection(sales_admin, invoice):
    data = {'previous_status': invoice.status, 'status': BillingInvoice.STATUS_DUE}
    assert sales_admin.post(payment_url(invoice), data).status_code == 302
    with scope(event=invoice.event, organizer=invoice.organizer):
        invoice.refresh_from_db()
        assert invoice.status == BillingInvoice.STATUS_PENDING
        logs = LogEntry.objects.filter(event=invoice.event, action_type='eventyay.billing.invoice.status.changed')
        assert not logs.exists()


def test_mismatched_event_cannot_access_another_invoice(sales_admin, invoice):
    other = Event.objects.create(organizer=invoice.organizer, name='Other event', slug='other-event', date_from=now())
    url = reverse('eventyay_admin:admin.sales.payment', kwargs={'event_id': other.pk, 'pk': invoice.pk})
    assert sales_admin.get(url).status_code == 404
    data = {'previous_status': invoice.status, 'status': BillingInvoice.STATUS_PAID}
    assert sales_admin.post(url, data).status_code == 404


def test_admin_can_distinguish_a_manual_paid_status_from_a_stripe_payment(sales_admin, invoice):
    url = payment_url(invoice)
    data = {'previous_status': invoice.status, 'status': BillingInvoice.STATUS_PAID}
    assert sales_admin.post(url, data).status_code == 302
    response = sales_admin.get(url)
    assert b'<dt>Marked as paid manually</dt>' in response.content
    assert response.context['marked_paid_at'] is not None
    assert b'Payment details are unavailable' not in response.content
    assert b'<dt>Payment date</dt>' not in response.content

    tasks.update_billing_invoice_information(str(invoice.pk))
    content = sales_admin.get(url).content
    assert b'<dt>Payment method</dt><dd>stripe</dd>' in content
    assert b'<dt>Payment date</dt>' in content
    assert b'Marked as paid manually' not in content


@pytest.mark.parametrize(
    ('manual', 'expected'),
    [
        (BillingInvoice.STATUS_FAILED, BillingInvoice.STATUS_PAID),
        (BillingInvoice.STATUS_DUE, BillingInvoice.STATUS_PAID),
        (BillingInvoice.STATUS_REFUNDING, BillingInvoice.STATUS_REFUNDING),
        (BillingInvoice.STATUS_REFUNDED, BillingInvoice.STATUS_REFUNDED),
        (BillingInvoice.STATUS_RESOLVED, BillingInvoice.STATUS_RESOLVED),
    ],
)
def test_late_payment_records_details_once_after_admin_edit(sales_admin, invoice, manual, expected):
    url = payment_url(invoice)
    previous = invoice.status
    if manual == BillingInvoice.STATUS_DUE:
        # Pending already displays as Due. Move out of automatic collection first.
        previous = BillingInvoice.STATUS_FAILED
        assert sales_admin.post(url, {'previous_status': invoice.status, 'status': previous}).status_code == 302
    assert sales_admin.post(url, {'previous_status': previous, 'status': manual}).status_code == 302
    with scope(event=invoice.event, organizer=invoice.organizer):
        invoice.refresh_from_db()
        assert invoice.status == manual
        tasks.update_billing_invoice_information(str(invoice.pk))
        invoice.refresh_from_db()
        assert invoice.status == expected
        assert invoice.payment_method == 'stripe'
        assert not invoice.reminder_enabled
        paid_at = invoice.paid_datetime
        assert paid_at is not None
        tasks.update_billing_invoice_information(str(invoice.pk))
        invoice.refresh_from_db()
        assert invoice.paid_datetime == paid_at
        assert invoice.status == expected


@pytest.mark.parametrize('status', [BillingInvoice.STATUS_CANCELED, BillingInvoice.STATUS_EXPIRED])
def test_payment_reconciliation_leaves_system_closed_invoices_unchanged(invoice, status):
    with scope(event=invoice.event, organizer=invoice.organizer):
        invoice.status = status
        invoice.save(update_fields=['status'])
        tasks.update_billing_invoice_information(str(invoice.pk))
        invoice.refresh_from_db()
        assert invoice.status == status
        assert invoice.paid_datetime is None
        assert invoice.payment_method is None


@pytest.fixture
def scheduled_invoice(invoice, settings):
    settings.TIME_ZONE = 'UTC'
    with scope(event=invoice.event, organizer=invoice.organizer):
        OrganizerBillingModel.objects.filter(organizer=invoice.organizer).update(
            stripe_customer_id='cus_test', stripe_payment_method_id='pm_test'
        )
        invoice.monthly_bill = datetime.today().date().replace(day=1) - relativedelta(months=1)
        invoice.reminder_schedule = [1]
        invoice.save(update_fields=['monthly_bill', 'reminder_schedule'])
    return invoice


@pytest.mark.parametrize('job', ['charge', 'retry', 'reminder', 'expiry'])
def test_billing_worker_skips_invoice_changed_after_selection(sales_admin, scheduled_invoice, job):
    invoice = scheduled_invoice
    if job == 'expiry':
        with scope(event=invoice.event, organizer=invoice.organizer):
            BillingInvoice.objects.filter(pk=invoice.pk).update(created_at=now() - timedelta(days=40))

    # Run the real admin POST just after the worker has read the old pending row.
    def change_status(sender, instance, **kwargs):
        if instance.pk == invoice.pk:
            post_init.disconnect(change_status, sender=BillingInvoice)
            data = {'previous_status': invoice.status, 'status': BillingInvoice.STATUS_RESOLVED}
            assert sales_admin.post(payment_url(invoice), data).status_code == 302

    post_init.connect(change_status, sender=BillingInvoice)
    try:
        with (
            patch.object(tasks, 'is_legacy_billing_collection_disabled', return_value=False),
            patch.object(tasks, 'process_auto_billing_charge_stripe') as charge,
            patch.object(tasks, 'retry_payment') as retry,
            patch.object(tasks, 'billing_invoice_send_email') as send,
        ):
            if job == 'charge':
                tasks.process_auto_billing_charge.run()
            elif job == 'retry':
                tasks.retry_failed_payment.run()
            else:
                tasks.check_billing_status_for_warning.run()
            charge.assert_not_called()
            retry.assert_not_called()
            send.assert_not_called()
    finally:
        post_init.disconnect(change_status, sender=BillingInvoice)
    with scope(event=invoice.event, organizer=invoice.organizer):
        invoice.refresh_from_db()
        invoice.event.refresh_from_db()
        assert invoice.status == BillingInvoice.STATUS_RESOLVED
        assert invoice.last_reminder_datetime is None
        assert invoice.event.live


@pytest.mark.parametrize('expired', [False, True])
def test_warning_worker_still_handles_pending_invoices(scheduled_invoice, expired):
    invoice = scheduled_invoice
    with (
        scope(event=invoice.event, organizer=invoice.organizer),
        patch.object(tasks, 'billing_invoice_send_email') as send,
    ):
        if expired:
            BillingInvoice.objects.filter(pk=invoice.pk).update(created_at=now() - timedelta(days=40))
        tasks.check_billing_status_for_warning.run()
        invoice.refresh_from_db()
        if expired:
            send.assert_not_called()
            assert invoice.status == BillingInvoice.STATUS_EXPIRED
            assert not invoice.event.live
        else:
            send.assert_called_once()
            assert invoice.status == BillingInvoice.STATUS_PENDING
            assert invoice.last_reminder_datetime is not None
            assert invoice.next_reminder_datetime is not None


@pytest.mark.parametrize('edit_during_retrieval', [False, True])
def test_stripe_confirmation_rechecks_invoice_after_retrieval(sales_admin, scheduled_invoice, edit_during_retrieval):
    invoice = scheduled_invoice
    intent = Mock()

    def retrieve(intent_id):
        assert intent_id == invoice.stripe_payment_intent_id
        if edit_during_retrieval:
            data = {'previous_status': invoice.status, 'status': BillingInvoice.STATUS_PAID}
            assert sales_admin.post(payment_url(invoice), data).status_code == 302
        return intent

    with (
        patch.object(stripe_utils, 'get_stripe_secret_key', return_value='test'),
        patch.object(stripe_utils.stripe, 'api_key', 'test'),
        patch.object(stripe_utils.stripe.PaymentIntent, 'retrieve', side_effect=retrieve) as lookup,
    ):
        tasks.retry_failed_payment.run()
    lookup.assert_called_once_with(invoice.stripe_payment_intent_id)
    if edit_during_retrieval:
        intent.confirm.assert_not_called()
    else:
        intent.confirm.assert_called_once_with(payment_method='pm_test')
