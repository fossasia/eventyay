"""
Apply the current anonymization rules to ticketing data that an older version already anonymized.

Orders record the version of the rules last applied to them, and completed event runs record the version
applied to their event-level records. Anything older is anonymized again. Where the event still has a
restorable encrypted copy, the data that the newer rules remove is added to that copy first, so restoring
it recovers the captured fields. Expired cart uploads are permanently removed.
The original contents of the copy are never replaced.

Nothing here sends email, triggers webhooks or changes amounts, taxes or invoice numbers.
"""

from dataclasses import dataclass, field

from django.db import transaction
from django_scopes import scope

from eventyay.base.anonymizer import ANONYMIZATION_VERSION, apply_ticketing_anonymizers, snapshot_rows
from eventyay.base.models import CartPosition, Event, EventAnonymizationRun, Order
from eventyay.base.services.anonymization_files import flush_deletions
from eventyay.base.services.anonymization_trash import EVENT_PART, part_exists, read_part, snapshot_is_live, update_part
from eventyay.base.services.anonymize import anonymize_order_mail_recipients
from eventyay.base.services.event_anonymization import (
    anonymize_cart_answers,
    clean_cart_meta_info,
    event_record_groups,
    is_anonymization_run_stalled,
    snapshot_order,
)


@dataclass
class RemediationResult:
    orders: int = 0
    event_records: bool = False
    skipped: str = ''
    order_codes: list[str] = field(default_factory=list)


def outdated_orders(event: Event):
    return Order.objects.filter(event=event, is_anonymized=True, anonymization_version__lt=ANONYMIZATION_VERSION)


def needs_event_records(run: EventAnonymizationRun | None) -> bool:
    return bool(
        run
        and run.status == EventAnonymizationRun.Status.COMPLETED
        and not run.restored_at
        and run.records_version < ANONYMIZATION_VERSION
    )


def reapply_order(event: Event, order_pk: int, anonymizers: dict) -> bool:
    with transaction.atomic():
        Event.objects.select_for_update().get(pk=event.pk)
        run = EventAnonymizationRun.objects.select_for_update().filter(event=event).first()
        if run and run.status == EventAnonymizationRun.Status.RUNNING and not is_anonymization_run_stalled(run):
            return False
        order = outdated_orders(event).select_for_update().filter(pk=order_pk).first()
        if order is None:
            return False
        if run and run.keep_trash and snapshot_is_live(run) and part_exists(run, order.pk):
            snapshot_order(run, order, anonymizers)
        apply_ticketing_anonymizers(order, anonymizers)
        anonymize_order_mail_recipients(order)
        order.log_action('eventyay.event.order.anonymization.reapplied', data={'version': ANONYMIZATION_VERSION})
    return True


def reapply_event_records(event: Event) -> bool:
    """
    Apply the event-level rules added since the run completed. Use the captured cart IDs when a copy
    survives, since the original cutoff was slightly earlier than the completion timestamp.
    """
    with transaction.atomic():
        Event.objects.select_for_update().get(pk=event.pk)
        run = EventAnonymizationRun.objects.select_for_update().filter(event=event).first()
        if not needs_event_records(run):
            return False
        groups = event_record_groups(event, run.finished)
        carts, _ = groups['carts']
        answers, fields = groups['cart_answers']
        has_copy = run.keep_trash and snapshot_is_live(run)
        if has_copy:
            captured = read_part(run, EVENT_PART)['carts']
            carts = carts.filter(pk__in=list(captured))
            answers = answers.filter(cartposition__in=carts)
        new_groups = {'cart_answers': (answers, fields)}
        if has_copy:
            update_part(run, EVENT_PART, snapshot_rows(new_groups))
        anonymize_cart_answers(event, new_groups)
        for cart in carts.exclude(meta_info__isnull=True).exclude(meta_info='').iterator():
            cleaned = clean_cart_meta_info(cart.meta_info)
            if cleaned != cart.meta_info:
                CartPosition.objects.filter(pk=cart.pk).update(meta_info=cleaned)
        run.records_version = ANONYMIZATION_VERSION
        run.save(update_fields=['records_version'])
    return True


def reapply_ticketing_anonymization(event: Event, dry_run: bool = False) -> RemediationResult:
    result = RemediationResult()
    with scope(organizer=event.organizer, event=event):
        run = EventAnonymizationRun.objects.filter(event=event).first()
        if run and run.status == EventAnonymizationRun.Status.RUNNING and not is_anonymization_run_stalled(run):
            result.skipped = 'An anonymization run of this event is in progress.'
            return result
        order_ids = list(outdated_orders(event).order_by('pk').values_list('pk', flat=True))
        if dry_run:
            result.orders = len(order_ids)
            result.order_codes = list(outdated_orders(event).order_by('pk').values_list('code', flat=True))
            result.event_records = needs_event_records(run)
            return result
        flush_deletions(event.pk)
        anonymizers = event.get_ticketing_anonymizers()
        for pk in order_ids:
            if reapply_order(event, pk, anonymizers):
                result.orders += 1
        result.event_records = reapply_event_records(event)
        if result.orders or result.event_records:
            event.log_action(
                'eventyay.event.ticketing_data.anonymization.reapplied',
                data={'orders': result.orders, 'event_records': result.event_records, 'version': ANONYMIZATION_VERSION},
            )
    return result
