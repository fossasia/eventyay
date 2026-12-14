"""
Ticketing anonymizers replace the identity of buyers and attendees on an order.

Anonymization never deletes records: orders, positions, answers, payments, invoices and check-ins stay,
so reports and statistics still add up. Only the fields that tell *who* someone was are replaced, and
the remaining data stays attached to an anonymous buyer or attendee.

Plugins take part by returning a ``BaseTicketingAnonymizer`` subclass from the
``register_ticketing_anonymizers`` signal.
"""

import json

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import QuerySet, TextField
from django.db.models.functions import Cast
from django.dispatch import receiver
from django.utils.translation import gettext_lazy as _
from phonenumber_field.modelfields import PhoneNumberField

from eventyay.base.models import (
    CachedCombinedTicket,
    CachedTicket,
    Event,
    InvoiceAddress,
    InvoiceLine,
    Order,
)
from eventyay.base.models.orders import generate_secret
from eventyay.base.services.invoices import invoice_pdf
from eventyay.base.shredder import shred_log_fields
from eventyay.base.signals import register_ticketing_anonymizers
from eventyay.helpers.anonymization import ANONYMIZED_NAME, anonymized_email, is_anonymized_email


REDACTED = '█'

ORDER_LOG_IDENTITY_FIELDS = (
    'old_email',
    'new_email',
    'recipient',
    'message',
    'subject',
    'old_phone',
    'new_phone',
    'attendee_name',
    'attendee_name_parts',
    'company',
    'street',
    'zipcode',
    'city',
    'name_parts',
    'name_cached',
)
PAYMENT_INFO_KEPT_KEYS = frozenset(
    {'id', 'status', 'state', 'amount', 'currency', 'transaction_id', 'payment_id', 'update_time', 'created'}
)
POSITION_LOG_IDENTITY_FIELDS = frozenset(
    {'attendee_name', 'attendee_email', 'company', 'street', 'zipcode', 'city', 'state', 'country'}
)


def anonymize_line_description(description: str, attendee_name: str) -> str:
    """
    Replace the attendee name in an invoice line description. The description starts with the product name,
    and everything after the first line break (the attendee line and printed answers) can mention the
    attendee, so only that part is changed.
    """
    product, separator, details = description.partition('<br />')
    return product + separator + details.replace(attendee_name, ANONYMIZED_NAME)


def anonymize_unknown_payment_info(info: str) -> str:
    """
    Reduce stored payment info of a provider that is not available for the event, for example because its
    plugin was disabled after the payment. Without the provider we cannot tell which values identify the
    payer, so only well-known reconciliation keys stay and every other value is masked.
    """
    try:
        data = json.loads(info)
    except ValueError:
        return '{}'
    if not isinstance(data, dict):
        return '{}'
    masked = {
        key: value if key in PAYMENT_INFO_KEPT_KEYS or value in (None, '', [], {}) else REDACTED
        for key, value in data.items()
    }
    masked['_shredded'] = True
    return json.dumps(masked)


type SnapshotGroups = dict[str, tuple[QuerySet, tuple[str, ...]]]


def snapshot_rows(groups: SnapshotGroups) -> dict:
    """Lock the rows whose identity columns will be changed in this transaction."""
    data = {}
    for name, (queryset, fields) in groups.items():
        columns = [
            Cast(field, output_field=TextField())
            if isinstance(queryset.model._meta.get_field(field), PhoneNumberField)
            else field
            for field in fields
        ]
        data[name] = {
            str(pk): dict(zip(fields, values, strict=True))
            for pk, *values in queryset.select_for_update(of=('self',)).values_list('pk', *columns)
        }
    return data


def restore_rows(groups: SnapshotGroups, data: dict) -> None:
    if not isinstance(data, dict) or data.keys() != groups.keys():
        raise ValidationError(_('The snapshot groups do not match this anonymizer.'))
    for name, (queryset, fields) in groups.items():
        if not isinstance(data[name], dict):
            raise ValidationError(_('The encrypted copy contains an invalid row group.'))
        for pk, values in data[name].items():
            if not isinstance(values, dict) or values.keys() != set(fields):
                raise ValidationError(_('The snapshot fields do not match this anonymizer.'))
            queryset.filter(pk=pk).update(**values)


class BaseTicketingAnonymizer:
    """
    Base class for anonymizers. Subclasses replace identity data they own for one order at a time and
    must be safe to run more than once on the same order.

    For encrypted trash, implement snapshot_groups() for field-level capture and restore by PK,
    or override both snapshot() and restore(). Snapshots must be JSON-serializable and version
    compatible. The methods run in database transactions. Scope queries to the supplied order,
    lock rows before capturing them, and defer external side effects until commit. Do not restore
    deleted records, generated files, or revoked access links.
    """

    identifier: str
    verbose_name: str

    def __init__(self, event: Event):
        self.event = event
        self.pending_file_deletions: list[str] | None = None

    def __str__(self) -> str:
        return self.identifier

    def snapshot_groups(self, order: Order) -> SnapshotGroups:
        raise ValidationError(
            _('This anonymizer does not support encrypted trash: %(name)s'), params={'name': self.identifier}
        )

    def snapshot(self, order: Order) -> dict:
        return snapshot_rows(self.snapshot_groups(order))

    def restore(self, order: Order, data: dict) -> None:
        restore_rows(self.snapshot_groups(order), data)

    def anonymize_order(self, order: Order) -> None:
        raise NotImplementedError()  # NOQA


class OrderContactAnonymizer(BaseTicketingAnonymizer):
    identifier = 'order_contact'
    verbose_name = _('Order contact details')

    def snapshot_groups(self, order: Order) -> SnapshotGroups:
        return {
            'order': (
                Order.objects.filter(event=self.event, pk=order.pk),
                ('email', 'phone', 'email_known_to_work', 'meta_info', 'comment'),
            ),
        }

    def anonymize_order(self, order: Order) -> None:
        # Accounts are linked to orders only by email address, so a unique placeholder unlinks the order
        # from every account. Mail is never sent to placeholder addresses.
        if order.email and not is_anonymized_email(order.email):
            order.email = anonymized_email('order')
        order.phone = None
        order.email_known_to_work = False
        # Rotating the secret stops the order links in earlier emails from opening the order.
        order.secret = generate_secret()
        meta = order.meta_info_data
        if meta and 'contact_form_data' in meta:
            del meta['contact_form_data']
            order.meta_info = json.dumps(meta)
        if order.comment:
            order.comment = 'Anonymized order ticketing data'
        order.save(update_fields=['email', 'phone', 'email_known_to_work', 'secret', 'meta_info', 'comment'])


class AttendeeAnonymizer(BaseTicketingAnonymizer):
    identifier = 'attendees'
    verbose_name = _('Attendee details')

    def snapshot_groups(self, order: Order) -> SnapshotGroups:
        return {
            'positions': (
                order.all_positions.all(),
                (
                    'attendee_email', 'attendee_name_cached', 'attendee_name_parts', 'company',
                    'street', 'zipcode', 'city', 'state', 'country', 'meta_info',
                ),
            ),
        }

    def anonymize_order(self, order: Order) -> None:
        for position in order.all_positions.all():
            # Like the order secret, this stops ticket page links in earlier emails from working.
            position.web_secret = generate_secret()
            if position.attendee_email and not is_anonymized_email(position.attendee_email):
                position.attendee_email = anonymized_email('attendee')
            if position.attendee_name_parts:
                position.attendee_name_parts = {'_legacy': ANONYMIZED_NAME}
                position.attendee_name_cached = ANONYMIZED_NAME
            else:
                position.attendee_name_cached = None
            position.company = None
            position.street = None
            position.zipcode = None
            position.city = None
            position.state = None
            position.country = None
            meta = position.meta_info_data
            if meta and 'attendee_form_data' in meta:
                del meta['attendee_form_data']
                position.meta_info = json.dumps(meta)
            position.save(
                update_fields=[
                    'attendee_email',
                    'attendee_name_cached',
                    'attendee_name_parts',
                    'company',
                    'street',
                    'zipcode',
                    'city',
                    'state',
                    'country',
                    'meta_info',
                    'web_secret',
                ]
            )


class InvoiceAddressAnonymizer(BaseTicketingAnonymizer):
    identifier = 'invoice_address'
    verbose_name = _('Billing address')

    def snapshot_groups(self, order: Order) -> SnapshotGroups:
        return {
            'address': (
                InvoiceAddress.objects.filter(order=order),
                (
                    'name_cached', 'name_parts', 'company', 'street', 'zipcode', 'city', 'state', 'country',
                    'country_old', 'vat_id', 'vat_id_validated', 'custom_field', 'internal_reference', 'beneficiary',
                ),
            ),
        }

    def anonymize_order(self, order: Order) -> None:
        try:
            address = order.invoice_address
        except InvoiceAddress.DoesNotExist:
            return
        # save() derives name_cached from name_parts.
        address.name_parts = {'_legacy': ANONYMIZED_NAME} if address.name_parts else {}
        address.company = ''
        address.street = ''
        address.zipcode = ''
        address.city = ''
        address.state = ''
        address.country = ''
        address.country_old = ''
        address.vat_id = ''
        address.vat_id_validated = False
        address.custom_field = ''
        address.internal_reference = ''
        address.beneficiary = ''
        address.save(
            update_fields=[
                'name_cached',
                'name_parts',
                'company',
                'street',
                'zipcode',
                'city',
                'state',
                'country',
                'country_old',
                'vat_id',
                'vat_id_validated',
                'custom_field',
                'internal_reference',
                'beneficiary',
            ]
        )


class InvoiceAnonymizer(BaseTicketingAnonymizer):
    identifier = 'invoices'
    verbose_name = _('Invoice buyer details')

    def snapshot_groups(self, order: Order) -> SnapshotGroups:
        return {
            'invoices': (
                order.invoices.all(),
                (
                    'invoice_to', 'invoice_to_company', 'invoice_to_name', 'invoice_to_street', 'invoice_to_zipcode',
                    'invoice_to_city', 'invoice_to_state', 'invoice_to_country', 'invoice_to_vat_id',
                    'invoice_to_beneficiary', 'internal_reference', 'custom_field',
                ),
            ),
            'lines': (InvoiceLine.objects.filter(invoice__order=order), ('description', 'attendee_name')),
        }

    def restore(self, order: Order, data: dict) -> None:
        super().restore(order, data)
        for invoice in order.invoices.filter(pk__in=data['invoices']).exclude(file='').exclude(file__isnull=True):
            old_pdf, storage = invoice.file.name, invoice.file.storage
            invoice.file = None
            invoice.save(update_fields=['file'])
            transaction.on_commit(lambda name=old_pdf, backend=storage: backend.delete(name), robust=True)

    def anonymize_order(self, order: Order) -> None:
        # The invoice stays with its number, lines, amounts and tax details. Only the buyer is replaced,
        # and the PDF is rendered again from the anonymized data.
        for invoice in order.invoices.prefetch_related('lines'):
            invoice.invoice_to = ANONYMIZED_NAME if invoice.invoice_to else ''
            invoice.invoice_to_company = None
            invoice.invoice_to_name = ANONYMIZED_NAME if invoice.invoice_to_name else None
            invoice.invoice_to_street = None
            invoice.invoice_to_zipcode = None
            invoice.invoice_to_city = None
            invoice.invoice_to_state = None
            invoice.invoice_to_country = None
            invoice.invoice_to_vat_id = None
            invoice.invoice_to_beneficiary = None
            invoice.internal_reference = ''
            invoice.custom_field = None
            for line in invoice.lines.all():
                if not line.attendee_name or line.attendee_name == ANONYMIZED_NAME:
                    continue
                line.description = anonymize_line_description(line.description, line.attendee_name)
                line.attendee_name = ANONYMIZED_NAME
                line.save(update_fields=['description', 'attendee_name'])
            old_pdf = invoice.file.name if invoice.file else None
            if old_pdf:
                # The reference is cleared inside the transaction, so a rollback restores it. The stored
                # file is only deleted once the transaction has committed.
                invoice.file = None
            invoice.save(
                update_fields=[
                    'invoice_to',
                    'invoice_to_company',
                    'invoice_to_name',
                    'invoice_to_street',
                    'invoice_to_zipcode',
                    'invoice_to_city',
                    'invoice_to_state',
                    'invoice_to_country',
                    'invoice_to_vat_id',
                    'invoice_to_beneficiary',
                    'internal_reference',
                    'custom_field',
                    'file',
                ]
            )
            if old_pdf and not invoice.shredded:
                if self.pending_file_deletions is not None:
                    self.pending_file_deletions.append(old_pdf)
                else:
                    invoice_file = invoice.file
                    transaction.on_commit(lambda name=old_pdf, storage=invoice_file.storage: storage.delete(name))
                invoice_pdf(invoice.pk)


class PaymentInfoAnonymizer(BaseTicketingAnonymizer):
    identifier = 'payment_info'
    verbose_name = _('Payment details')

    def snapshot_groups(self, order: Order) -> SnapshotGroups:
        return {
            'payments': (order.payments.all(), ('info',)),
            'refunds': (order.refunds.all(), ('info',)),
        }

    def anonymize_order(self, order: Order) -> None:
        # Each payment provider knows which parts of its stored response identify the payer, and keeps
        # transaction IDs, amounts and status for reconciliation.
        providers = self.event.get_payment_providers()
        for obj in (*order.payments.all(), *order.refunds.all()):
            provider = providers.get(obj.provider)
            if provider:
                provider.shred_payment_info(obj)
            elif obj.info and obj.info != '{}':
                obj.info = anonymize_unknown_payment_info(obj.info)
                obj.save(update_fields=['info'])


class CachedTicketAnonymizer(BaseTicketingAnonymizer):
    identifier = 'cached_tickets'
    verbose_name = _('Generated ticket files')

    def snapshot_groups(self, order: Order) -> SnapshotGroups:
        return {}

    def restore(self, order: Order, data: dict) -> None:
        self.anonymize_order(order)

    def anonymize_order(self, order: Order) -> None:
        # Ticket files can print the attendee name. They are generated again on the next download.
        CachedTicket.objects.filter(order_position__order=order).delete()
        CachedCombinedTicket.objects.filter(order=order).delete()


class OrderLogAnonymizer(BaseTicketingAnonymizer):
    identifier = 'order_logs'
    verbose_name = _('Personal data in order logs')

    def snapshot_groups(self, order: Order) -> SnapshotGroups:
        return {
            'logs': (order.all_logentries().filter(event=self.event), ('data', 'shredded')),
        }

    def anonymize_order(self, order: Order) -> None:
        for entry in order.all_logentries().filter(event=self.event):
            data = entry.parsed_data
            if not isinstance(data, dict):
                continue
            if any(field in data for field in ORDER_LOG_IDENTITY_FIELDS):
                shred_log_fields(entry, banlist=ORDER_LOG_IDENTITY_FIELDS)
                data = entry.parsed_data
            if entry.action_type != 'eventyay.event.order.modified':
                continue
            changed = False
            rows = data.get('data')
            if isinstance(rows, list):
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    for key in row:
                        if key == 'attendee_name_parts':
                            row[key] = {'_legacy': REDACTED}
                            changed = True
                        elif key in POSITION_LOG_IDENTITY_FIELDS:
                            row[key] = REDACTED
                            changed = True
            invoice_data = data.get('invoice_data')
            if isinstance(invoice_data, dict):
                for key, value in invoice_data.items():
                    if value:
                        invoice_data[key] = REDACTED
                        changed = True
            if changed:
                entry.data = json.dumps(data)
                entry.shredded = True
                entry.save(update_fields=['data', 'shredded'])


@receiver(register_ticketing_anonymizers, dispatch_uid='ticketing_anonymizers_builtin')
def register_core_anonymizers(sender: Event, **kwargs) -> list[type[BaseTicketingAnonymizer]]:
    return [
        OrderContactAnonymizer,
        AttendeeAnonymizer,
        InvoiceAddressAnonymizer,
        InvoiceAnonymizer,
        PaymentInfoAnonymizer,
        CachedTicketAnonymizer,
        OrderLogAnonymizer,
    ]
