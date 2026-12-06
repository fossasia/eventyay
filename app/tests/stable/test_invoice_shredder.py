import os
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.files.base import ContentFile
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Invoice, InvoiceLine, Order
from eventyay.base.shredder import InvoiceShredder


def make_invoice(event, order, with_file):
    invoice = Invoice.objects.create(
        order=order,
        event=event,
        organizer=event.organizer,
        prefix='INV-',
        invoice_no='00001',
        full_invoice_no='INV-00001',
        date=now().date(),
        invoice_to='ACME Corp\nJane Doe\n123 Main St',
        invoice_to_company='ACME Corp',
        invoice_to_name='Jane Doe',
        invoice_to_street='123 Main St',
        invoice_to_zipcode='12345',
        invoice_to_city='Tech City',
        invoice_to_state='BW',
        invoice_to_country='DE',
        invoice_to_vat_id='DE123456789',
        invoice_to_beneficiary='Beneficiary Ltd',
        footer_text='ACME Corp, Jane Doe',
        introductory_text='Hello Jane',
        internal_reference='Jane PO',
        custom_field='Jane custom',
    )
    if with_file:
        invoice.file.save('invoice.pdf', ContentFile(b'%PDF fake'))
    InvoiceLine.objects.create(
        invoice=invoice,
        description='Ticket for Jane Doe',
        attendee_name='Jane Doe',
        gross_value=Decimal('23.00'),
        tax_value=Decimal('0.00'),
        tax_rate=Decimal('0.00'),
    )
    return invoice


@pytest.mark.django_db
@pytest.mark.parametrize('with_file', [True, False])
def test_invoice_shredder_masks_structured_fields_with_and_without_pdf(event, with_file):
    with scope(organizer=event.organizer, event=event):
        order = Order.objects.create(
            code='SHRED',
            event=event,
            email='jane@example.com',
            status=Order.STATUS_PAID,
            datetime=now(),
            expires=now() + timedelta(days=10),
            total=Decimal('23.00'),
        )
        invoice = make_invoice(event, order, with_file)
        stored_path = invoice.file.path if with_file else None

        InvoiceShredder(event).shred_data()

        invoice.refresh_from_db()
        assert invoice.shredded
        assert not invoice.file
        if stored_path:
            assert not os.path.exists(stored_path)
        for field in (
            'invoice_to',
            'invoice_to_company',
            'invoice_to_name',
            'invoice_to_street',
            'invoice_to_zipcode',
            'invoice_to_city',
            'invoice_to_state',
            'invoice_to_vat_id',
            'invoice_to_beneficiary',
            'footer_text',
            'internal_reference',
            'custom_field',
        ):
            assert getattr(invoice, field) == '█', field
        assert not invoice.invoice_to_country
        assert invoice.lines.get().description == '█'
        assert not invoice.lines.get().attendee_name
        assert invoice.full_invoice_no == 'INV-00001'
