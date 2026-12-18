"""
Ticketing anonymizers replace the identity of buyers and attendees on an order.

Anonymization never deletes records: orders, positions, answers, payments, invoices and check-ins stay,
so reports and statistics still add up. Only the data that tells *who* someone was is replaced, and the
remaining data stays attached to an anonymous buyer or attendee. Answers to questions are kept only when
they match a checkbox or selected option (whose label can itself identify someone); every other
answer and uploaded file is removed.

Plugins take part by returning a ``BaseTicketingAnonymizer`` subclass from the
``register_ticketing_anonymizers`` signal.
"""

import json
import os
import re

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q, QuerySet, TextField
from django.db.models.functions import Cast
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django.utils.translation import gettext_lazy as _
from phonenumber_field.modelfields import PhoneNumberField

from eventyay.base.models import (
    CachedCombinedTicket,
    CachedFile,
    CachedTicket,
    Event,
    InvoiceAddress,
    InvoiceLine,
    LogEntry,
    Order,
    Question,
    QuestionAnswer,
    Team,
    User,
)
from eventyay.base.models.orders import generate_secret
from eventyay.base.services.anonymization_files import queue_deletion
from eventyay.base.services.invoices import invoice_pdf
from eventyay.base.shredder import shred_log_fields
from eventyay.base.signals import register_ticketing_anonymizers
from eventyay.helpers.anonymization import ANONYMIZED_NAME, anonymized_email, is_anonymized_email


REDACTED = '█'

# Raise this whenever the anonymizers remove more data, so that orders anonymized by an older version are
# picked up again by the ``reapply_ticketing_anonymization`` command and by resumed event runs.
ANONYMIZATION_VERSION = 1

ORDER_LOG_IDENTITY_FIELDS = (
    'old_email',
    'new_email',
    'recipient', 'recipients', 'sender', 'email', 'name', 'fullname', 'first_name', 'last_name',
    'phone', 'attachments', 'body', 'bcc', 'cc', 'reply_to', 'attendee_email', 'address',
    'message',
    'subject',
    'old_phone',
    'new_phone',
    'attendee_name',
    'attendee_name_parts',
    'company',
    'job_title',
    'street',
    'zipcode',
    'city',
    'name_parts',
    'name_cached',
    # Free text written about the order. It is replaced on the order itself, so its logged copies go too.
    'comment',
    'new_comment',
    'note',
)
PAYMENT_INFO_KEPT_KEYS = frozenset(
    {'id', 'status', 'state', 'amount', 'currency', 'transaction_id', 'payment_id', 'update_time', 'created'}
)
POSITION_LOG_IDENTITY_FIELDS = frozenset(
    {'attendee_name', 'attendee_email', 'company', 'job_title', 'street', 'zipcode', 'city', 'state', 'country'}
)
# Answers of these types are a choice among values the organizer defined, the same for every attendee, so
# they are kept for statistics. Free text added through an "Other" option is removed. Answers of every other
# type, including types added later, can contain anything and are removed.
KEPT_ANSWER_TYPES = frozenset({Question.TYPE_BOOLEAN, *Question.OPTION_TYPES})
# Keys of ``meta_info['question_form_data']`` that only configure the layout of the attendee's badge.
KEPT_QUESTION_FORM_KEYS = frozenset({'badge_hidden_fields'})

LINE_BREAK = re.compile(r'<br\s*/?>')


def anonymize_line_description(description: str, attendee_name: str | None, has_subevent: bool) -> str:
    """
    Reduce the description of an invoice line for an order position to what identifies the product.

    ``build_invoice`` writes the product (with variation and add-on marker), then optionally the attendee,
    the text of plugins, answers printed on invoices and finally the date of the event series. The product
    and the date stay, the attendee line keeps its label with a placeholder, and everything else is removed:
    plugin text and printed answers can contain anything. The result does not change when applied again.
    """
    product, *details = LINE_BREAK.split(description)
    kept = [product]
    date = details.pop() if has_subevent and details else None
    if attendee_name and details and attendee_name in details[0]:
        kept.append(details[0].replace(attendee_name, ANONYMIZED_NAME))
    if date is not None:
        kept.append(date)
    return '<br />'.join(kept)


def clean_question_form_data(meta: dict) -> bool:
    """
    Remove what attendees entered into fields that plugins add to the questions form, such as the text
    printed on their badge. Only badge layout choices stay. Returns whether ``meta`` changed.
    """
    changed = meta.pop('attendee_form_data', None) is not None
    form_data = meta.get('question_form_data')
    if form_data is None:
        return changed
    kept = (
        {key: value for key, value in form_data.items() if key in KEPT_QUESTION_FORM_KEYS}
        if isinstance(form_data, dict)
        else {}
    )
    if kept != form_data:
        changed = True
        if kept:
            meta['question_form_data'] = kept
        else:
            del meta['question_form_data']
    return changed


def anonymized_answer_values(answer: QuestionAnswer) -> tuple[str, str]:
    """The ``answer`` and ``other_answer`` an anonymized answer keeps."""
    if answer.question.type not in KEPT_ANSWER_TYPES:
        return REDACTED, ''
    if answer.question.type == Question.TYPE_BOOLEAN:
        return (answer.answer if answer.answer in {'True', 'False'} else REDACTED), ''
    # Stored text may predate a question type change or include an arbitrary "Other" suffix.
    labels = [str(option) for option in answer.options.all() if option.question_id == answer.question_id]
    return ', '.join(labels) or REDACTED, ''


def answer_file_key(answer_pk) -> str:
    return f'answer-{answer_pk}'


def queue_file_deletion(anonymizer: 'BaseTicketingAnonymizer', name: str) -> None:
    """Delete a stored file once the transaction has committed, so a rollback keeps it."""
    if anonymizer.pending_file_deletions is not None:
        anonymizer.pending_file_deletions.append(name)
    else:
        queue_deletion(anonymizer.event, name)


@receiver(pre_delete, sender=Team)
def record_deleted_team_members(sender, instance: Team, **kwargs) -> None:
    # Team log entries have no organizer FK once the team disappears.
    instance.organizer.log_action(
        'eventyay.organizer.team.archived',
        data={'team': instance.pk, 'members': list(instance.members.values_list('pk', flat=True))},
    )


def organizer_staff_user_ids(event: Event) -> set[int]:
    """
    Accounts whose actions on orders are organizer or administrator work: platform staff, current members
    of the organizer's teams and accounts that the organizer's team logs show as former members.
    """
    team_ids = list(Team.objects.filter(organizer_id=event.organizer_id).values_list('pk', flat=True))
    staff = set(User.objects.filter(Q(is_staff=True) | Q(teams__in=team_ids)).values_list('pk', flat=True))
    former_ids = set()
    for entry in event.organizer.all_logentries().filter(action_type='eventyay.organizer.team.archived'):
        history = entry.parsed_data
        team_ids.append(history['team'])
        former_ids.update(history['members'])
    former_emails = set()
    if team_ids:
        team_logs = LogEntry.all.filter(
            Q(action_type__startswith='eventyay.team.member.') | Q(action_type__startswith='pretix.team.member.'),
            content_type__app_label=Team._meta.app_label,
            content_type__model=Team._meta.model_name,
            object_id__in=team_ids,
        ).exclude(data='')
        for data in team_logs.values_list('data', flat=True).iterator():
            try:
                parsed = json.loads(data)
            except ValueError:
                continue
            if not isinstance(parsed, dict):
                continue
            if isinstance(parsed.get('user'), int):
                former_ids.add(parsed['user'])
            if isinstance(parsed.get('email'), str) and parsed['email']:
                former_emails.add(parsed['email'].lower())
    if former_emails:
        former_ids.update(
            User.objects.filter(email__in=former_emails).values_list('pk', flat=True)
        )
    return staff | former_ids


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

    Never change the fields of a group that has been released: encrypted copies made by older versions
    could no longer be restored. Add a new group instead, list it in ``optional_groups`` and make sure none
    of its fields is captured by another group, because a group added to an existing copy later is read
    from data that may already be anonymized.
    """

    identifier: str
    verbose_name: str
    # Groups that encrypted copies made by older versions do not contain.
    optional_groups: frozenset[str] = frozenset()

    def __init__(self, event: Event):
        self.event = event
        self.pending_file_deletions: list[str] | None = None
        # Set while an encrypted copy is written or restored. Anonymizers that remove stored files keep
        # encrypted copies of them here.
        self.snapshot_files = None

    def __str__(self) -> str:
        return self.identifier

    def snapshot_groups(self, order: Order) -> SnapshotGroups:
        raise ValidationError(
            _('This anonymizer does not support encrypted trash: %(name)s'), params={'name': self.identifier}
        )

    def snapshot(self, order: Order) -> dict:
        return snapshot_rows(self.snapshot_groups(order))

    def restore(self, order: Order, data: dict) -> None:
        restore_rows(self.restorable_groups(order, data), data)

    def restorable_groups(self, order: Order, data) -> SnapshotGroups:
        groups = self.snapshot_groups(order)
        if not isinstance(data, dict):
            return groups
        return {name: group for name, group in groups.items() if name in data or name not in self.optional_groups}

    def anonymize_order(self, order: Order) -> None:
        raise NotImplementedError()  # NOQA


def apply_ticketing_anonymizers(
    order: Order,
    anonymizers: dict[str, BaseTicketingAnonymizer],
    pending_file_deletions: list[str] | None = None,
) -> None:
    """
    Run every anonymizer on ``order`` and record the logic version. Single-order, event-wide and repeated
    anonymization all go through this, so they remove the same data. Must run inside a transaction that
    holds the order's lock.
    """
    for handler in anonymizers.values():
        handler.pending_file_deletions = pending_file_deletions
        handler.anonymize_order(order)
    order.is_anonymized = True
    order.anonymization_version = ANONYMIZATION_VERSION
    order.save(update_fields=['is_anonymized', 'anonymization_version'])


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
    optional_groups = frozenset({'positions_extra'})

    def snapshot_groups(self, order: Order) -> SnapshotGroups:
        return {
            'positions': (
                order.all_positions.all(),
                (
                    'attendee_email', 'attendee_name_cached', 'attendee_name_parts', 'company',
                    'street', 'zipcode', 'city', 'state', 'country', 'meta_info',
                ),
            ),
            'positions_extra': (order.all_positions.all(), ('job_title',)),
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
            position.job_title = None
            position.street = None
            position.zipcode = None
            position.city = None
            position.state = None
            position.country = None
            meta = position.meta_info_data
            if isinstance(meta, dict) and clean_question_form_data(meta):
                position.meta_info = json.dumps(meta)
            position.save(
                update_fields=[
                    'attendee_email',
                    'attendee_name_cached',
                    'attendee_name_parts',
                    'company',
                    'job_title',
                    'street',
                    'zipcode',
                    'city',
                    'state',
                    'country',
                    'meta_info',
                    'web_secret',
                ]
            )


class QuestionAnswerAnonymizer(BaseTicketingAnonymizer):
    """
    Removes answers that could identify someone. The decision depends only on the question type, never on
    the question's wording, which organizers write in any language. Answers stay as rows, so statistics on
    how many attendees answered a question still add up.
    """

    identifier = 'question_answers'
    verbose_name = _('Answers to questions')

    def answers(self, order: Order) -> QuerySet:
        # Filtering through the position also covers answers of canceled positions.
        return QuestionAnswer.objects.filter(orderposition__order=order)

    def snapshot_groups(self, order: Order) -> SnapshotGroups:
        return {'answers': (self.answers(order), ('answer', 'other_answer', 'file'))}

    def snapshot(self, order: Order) -> dict:
        data = super().snapshot(order)
        if self.snapshot_files is not None:
            for answer in self.answers(order).exclude(file='').exclude(file__isnull=True):
                with answer.file.open('rb') as handle:
                    content = handle.read()
                self.snapshot_files.save(answer_file_key(answer.pk), content)
        return data

    def restore(self, order: Order, data: dict) -> None:
        super().restore(order, data)
        if self.snapshot_files is None:
            return
        for pk, values in data.get('answers', {}).items():
            name = values.get('file') if isinstance(values, dict) else None
            if not name:
                continue
            content = self.snapshot_files.read(answer_file_key(pk))
            if content is None:
                raise ValidationError(_('The encrypted copy is missing an uploaded answer.'))
            answer = self.answers(order).filter(pk=pk).first()
            if answer is None:
                continue
            # Saved under a new random name: the original file was deleted when the order was anonymized.
            answer.file.save(os.path.basename(name).split('.', 1)[-1], ContentFile(content), save=False)
            self.snapshot_files.track_restore(answer.file)
            QuestionAnswer.objects.filter(pk=answer.pk).update(file=answer.file.name, answer=f'file://{answer.file.name}')

    def anonymize_order(self, order: Order) -> None:
        for answer in self.answers(order).select_related('question').prefetch_related('options'):
            new_answer, new_other = anonymized_answer_values(answer)
            old_file = answer.file.name if answer.file else None
            if (new_answer, new_other, old_file) == (answer.answer, answer.other_answer, None):
                continue
            values = {'answer': new_answer, 'other_answer': new_other}
            if old_file:
                values['file'] = None
                queue_file_deletion(self, old_file)
            # QuestionAnswer.save() would touch the order for every answer, so the row is updated directly.
            QuestionAnswer.objects.filter(pk=answer.pk).update(**values)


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
    optional_groups = frozenset({'invoice_text'})
    verbose_name = _('Invoice buyer details')

    def snapshot_groups(self, order: Order) -> SnapshotGroups:
        return {
            'invoice_text': (order.invoices.all(), ('introductory_text', 'additional_text', 'payment_provider_text')),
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
        # The invoice stays with its number, date, lines, amounts and tax details. The buyer is replaced,
        # line descriptions are reduced to the product, and the PDF is rendered again from that data.
        # Invoices are never rebuilt from the order: that would change what was issued.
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
            invoice.introductory_text = invoice.additional_text = invoice.payment_provider_text = ''
            for line in invoice.lines.all():
                # Fee lines carry neither a product nor an attendee. Their text comes from the organizer or the
                # system and stays.
                if line.product_id is None and not line.attendee_name:
                    continue
                description = anonymize_line_description(
                    line.description, line.attendee_name, has_subevent=line.subevent_id is not None
                )
                attendee_name = ANONYMIZED_NAME if line.attendee_name else line.attendee_name
                if (description, attendee_name) != (line.description, line.attendee_name):
                    line.description = description
                    line.attendee_name = attendee_name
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
                    'introductory_text',
                    'additional_text',
                    'payment_provider_text',
                    'file',
                ]
            )
            if old_pdf:
                queue_file_deletion(self, old_pdf)
                if not invoice.shredded:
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
        # Ticket and badge files can print the attendee name. They are generated again on the next download.
        CachedTicket.objects.filter(order_position__order=order).delete()
        CachedCombinedTicket.objects.filter(order=order).delete()
        # Badge PDFs downloaded from the backend are kept as cached files for a few days. Deleting a cached
        # file removes its stored file at once, so this waits until the anonymization has committed.
        prefix = f'badges-v2-{self.event.pk}_{order.pk}_{order.code}'
        match = Q(filename=f'{prefix}.pdf') | Q(filename__startswith=f'{prefix}_')
        # Older filenames contain only a slug and order code. Leave ambiguous files to cache expiry.
        legacy = f'badges_{self.event.slug}_{order.code}'
        legacy_match = Q(filename=f'{legacy}.pdf') | Q(filename__startswith=f'{legacy}_')
        if CachedFile.objects.filter(legacy_match).exists() and not Event.objects.filter(
            slug=self.event.slug
        ).exclude(pk=self.event.pk).exists():
            match |= legacy_match
        badge_files = list(CachedFile.objects.filter(match).values_list('pk', flat=True))
        if badge_files:
            transaction.on_commit(lambda: self.delete_badges(badge_files), robust=True)

    @staticmethod
    @transaction.atomic
    def delete_badges(ids):
        # Lock before collecting file names so post_delete also sees a concurrent render's final path.
        for badge in CachedFile.objects.select_for_update().filter(pk__in=ids).order_by('pk'):
            badge.delete()


class OrderLogAnonymizer(BaseTicketingAnonymizer):
    identifier = 'order_logs'
    verbose_name = _('Personal data in order logs')
    optional_groups = frozenset({'log_users'})

    def __init__(self, event: Event):
        super().__init__(event)
        self._staff_user_ids: set[int] | None = None

    @property
    def staff_user_ids(self) -> set[int]:
        if self._staff_user_ids is None:
            self._staff_user_ids = organizer_staff_user_ids(self.event)
        return self._staff_user_ids

    def snapshot_groups(self, order: Order) -> SnapshotGroups:
        logs = order.all_logentries().filter(event=self.event)
        return {
            'logs': (logs, ('data', 'shredded')),
            'log_users': (logs, ('user',)),
        }

    def anonymize_order(self, order: Order) -> None:
        # Buyers who change or cancel their own order are recorded as the account that did it, and order
        # pages and the email history show that account's name. Accounts stay, so the reference to them is
        # removed instead. Organizer and administrator accounts stay recorded for the audit trail.
        order.all_logentries().filter(event=self.event, user__isnull=False, is_orga_action=False).exclude(
            user_id__in=self.staff_user_ids
        ).update(user=None)
        for entry in order.all_logentries().filter(event=self.event):
            data = entry.parsed_data
            if not isinstance(data, dict):
                continue
            if '.email.' in entry.action_type:
                # Plugins may add arbitrary headers or recipients to the message.
                shred_log_fields(entry, banlist=tuple(data))
                continue
            if any(field in data for field in ORDER_LOG_IDENTITY_FIELDS):
                shred_log_fields(entry, banlist=ORDER_LOG_IDENTITY_FIELDS)
                data = entry.parsed_data
            if entry.action_type not in {'eventyay.event.order.modified', 'pretix.event.order.modified'}:
                continue
            changed = False
            rows = data.get('data')
            if isinstance(rows, list):
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    for key in row:
                        if key == 'attendee_name_parts':
                            if row[key] != {'_legacy': REDACTED}:
                                row[key] = {'_legacy': REDACTED}
                                changed = True
                        elif key in POSITION_LOG_IDENTITY_FIELDS or key.startswith('question_'):
                            # Logged answers are removed whatever their type: the log keeps only what
                            # changed, not enough to tell which answers are safe to keep.
                            if row[key] != REDACTED:
                                row[key] = REDACTED
                                changed = True
            invoice_data = data.get('invoice_data')
            if isinstance(invoice_data, dict):
                for key, value in invoice_data.items():
                    if value and value != REDACTED:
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
        QuestionAnswerAnonymizer,
        InvoiceAddressAnonymizer,
        InvoiceAnonymizer,
        PaymentInfoAnonymizer,
        CachedTicketAnonymizer,
        OrderLogAnonymizer,
    ]
