import json
import logging
import threading
from contextlib import ExitStack
from datetime import datetime, timedelta
from functools import partial

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Max, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.dispatch import receiver
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django_scopes import scope, scopes_disabled
from kombu.exceptions import OperationalError as BrokerOperationalError

from eventyay.base.anonymizer import (
    ANONYMIZATION_VERSION,
    BaseTicketingAnonymizer,
    SnapshotGroups,
    anonymized_answer_values,
    apply_ticketing_anonymizers,
    clean_question_form_data,
    restore_rows,
    snapshot_rows,
)
from eventyay.base.models import (
    CartPosition,
    Event,
    EventAnonymizationRun,
    EventAnonymizationSnapshotPart,
    EventDataRetention,
    Invoice,
    Order,
    QuestionAnswer,
    SpeakerProfile,
    User,
    Voucher,
    WaitingListEntry,
)
from eventyay.base.models.profile import SPEAKER_PHOTO_FIELDS
from eventyay.base.services.anonymization_files import queue_deletion
from eventyay.base.services.anonymization_trash import (
    EVENT_PART,
    SnapshotFiles,
    delete_speaker_photos_on_commit,
    initialize_snapshot,
    part_exists,
    purge_snapshot,
    read_part,
    save_part,
    should_save_snapshot,
    snapshot_is_live,
    update_part,
)
from eventyay.base.services.tasks import EventTask
from eventyay.base.settings import GlobalSettingsObject
from eventyay.base.shredder import shred_log_fields
from eventyay.base.signals import periodic_task, ticketing_data_restored
from eventyay.celery_app import app
from eventyay.core.permissions import ORGANIZER_ROLES
from eventyay.helpers.anonymization import ANONYMIZED_NAME, anonymized_email
from eventyay.helpers.periodic import minimum_interval
from eventyay.plugins.sendmail.models import ComposingFor, EmailQueue, EmailQueueToUser


logger = logging.getLogger(__name__)

ANONYMIZATION_RUN_ACTIVE_TIMEOUT = 300
ANONYMIZATION_RUN_QUEUE_TIMEOUT = 1800
ANONYMIZATION_RUN_HEARTBEAT_INTERVAL = 60
ANONYMIZATION_RUN_STALL_GRACE = timedelta(minutes=2)


def mark_anonymization_run_active(run_pk: int, timeout: int = ANONYMIZATION_RUN_ACTIVE_TIMEOUT) -> None:
    cache.set(f'eventyay:anonymization_run_active:{run_pk}', True, timeout=timeout)


def clear_anonymization_run_active(run_pk: int) -> None:
    cache.delete(f'eventyay:anonymization_run_active:{run_pk}')


def is_anonymization_run_stalled(run: EventAnonymizationRun) -> bool:
    return (
        run.status == EventAnonymizationRun.Status.RUNNING
        and not cache.get(f'eventyay:anonymization_run_active:{run.pk}')
        and run.started <= now() - ANONYMIZATION_RUN_STALL_GRACE
    )


def ticketing_event_end(event: Event):
    """The latest end of the event and its sub-events, using start times when needed."""
    end = event.date_to or event.date_from
    if event.has_subevents:
        last = event.subevents.aggregate(last=Max(Coalesce('date_to', 'date_from')))['last']
        if last:
            end = max(end, last) if end else last
    return end


def ticketing_retention_dates(event: Event, policy: EventDataRetention) -> tuple[datetime | None, datetime | None]:
    end = ticketing_event_end(event)
    if end is None:
        return None, None
    base = end + timedelta(days=policy.days)
    return base, max(base, policy.postponed_until or base)


def anonymization_available_from(event: Event):
    """When ticketing data of ``event`` may be anonymized, or None if the event has no end date."""
    end = ticketing_event_end(event)
    if end is None:
        return None
    days = GlobalSettingsObject().settings.get('ticketing_retention_manual_min_days', default='14', as_type=int)
    return end + timedelta(days=days)


def check_event_end(event: Event) -> None:
    available_from = anonymization_available_from(event)
    if available_from is None or now() < available_from:
        raise ValidationError(_('The waiting period after this event has not ended.'))


def lock_event_end(event: Event) -> None:
    if event.has_subevents:
        list(event.subevents.select_for_update().values_list('pk', flat=True))


def check_automatic_retention_deadline(event: Event) -> None:
    policy = EventDataRetention.objects.filter(event=event, enabled=True).first()
    if policy is None:
        raise ValidationError(_('Automatic ticketing anonymization is no longer enabled.'))
    due = ticketing_retention_dates(event, policy)[1]
    if due is None or now() < due:
        raise ValidationError(_('The automatic ticketing anonymization deadline has not arrived.'))


def check_anonymization_deadline(event: Event, run: EventAnonymizationRun) -> None:
    lock_event_end(event)
    if run.trigger == EventAnonymizationRun.Trigger.AUTOMATIC:
        check_automatic_retention_deadline(event)
    else:
        check_event_end(event)


def clean_cart_meta_info(raw_meta: str | None) -> str | None:
    if not raw_meta:
        return raw_meta
    try:
        meta = json.loads(raw_meta)
    except ValueError:
        return '{}'
    if not isinstance(meta, dict):
        return '{}'
    clean_question_form_data(meta)
    return json.dumps(meta)


def unanonymized_orders(event: Event):
    """Orders that are not anonymized yet, or were anonymized by an older version of the anonymizers."""
    return Order.objects.filter(event=event).filter(
        Q(is_anonymized=False) | Q(anonymization_version__lt=ANONYMIZATION_VERSION)
    )


# Groups added after encrypted copies already existed. A restore skips them when
# an older copy does not contain them.
LATER_EVENT_GROUPS = ('video_speaker_profiles', 'cart_answers')


def groups_for_snapshot(groups: SnapshotGroups, data) -> SnapshotGroups:
    if not isinstance(data, dict):
        return groups
    return {name: group for name, group in groups.items() if name in data or name not in LATER_EVENT_GROUPS}


def fill_profile_names_from_restored_accounts(groups: SnapshotGroups, data) -> None:
    """Fill speaker profile names after restoring a copy made before they existed.

    Such a copy restores the account names but has no profile names. Empty
    names of profiles that were not removed take the restored account name.
    """
    if not isinstance(data, dict) or 'video_speaker_profiles' in data:
        return
    restored_user_ids = list(data.get('video_users') or {})
    if not restored_user_ids:
        return
    profiles, _ = groups['video_speaker_profiles']
    profiles.filter(user_id__in=restored_user_ids, removed_at__isnull=True).filter(
        Q(display_name__isnull=True) | Q(display_name='')
    ).update(
        display_name=Subquery(User.objects.filter(pk=OuterRef('user_id')).values('fullname')[:1])
    )


def event_record_groups(event: Event, cart_cutoff: datetime, *, restoring: bool = False) -> SnapshotGroups:
    organizers = User.objects.filter(event_grants__event=event, event_grants__role__in=ORGANIZER_ROLES)
    users = (
        User.objects.filter(event=event, is_staff=False)
        .exclude(token_id__endswith=':orga')
        .exclude(teams__isnull=False)
        .exclude(pk__in=organizers)
    )
    if not restoring:
        # Kiosk accounts belong to devices, not to attendees. Copies made before they were excluded still
        # contain them, so a restore keeps covering them.
        users = users.exclude(type=User.UserType.KIOSK)
    waiting = WaitingListEntry.objects.filter(event=event)
    vouchers = Voucher.objects.filter(event=event)
    if not restoring:
        vouchers = vouchers.filter(pk__in=waiting.values('voucher_id'))
    messages = EmailQueue.objects.filter(event=event, composing_for=ComposingFor.ATTENDEES)
    carts = CartPosition.objects.filter(event=event, expires__lte=cart_cutoff)
    return {
        'video_users': (users, ('profile', 'token_id', 'client_id', 'fullname', 'email')),
        # Speaker profiles copy the account name and photo, so clear those copies with the account.
        'video_speaker_profiles': (
            SpeakerProfile.objects.filter(event=event, user__in=users),
            ('display_name', *SPEAKER_PHOTO_FIELDS, 'photo_source', 'photo_license'),
        ),
        'waiting_list': (waiting, ('name_parts', 'name_cached', 'email', 'phone')),
        'vouchers': (vouchers, ('comment',)),
        'voucher_logs': (
            event.logentry_set.filter(action_type='eventyay.voucher.added.waitinglist'),
            ('data', 'shredded'),
        ),
        'carts': (
            carts,
            (
                'attendee_name_parts',
                'attendee_name_cached',
                'attendee_email',
                'city',
                'company',
                'job_title',
                'street',
                'zipcode',
                'state',
                'country',
                'cart_id',
                'meta_info',
            ),
        ),
        # Uploaded files of abandoned carts are deleted without an encrypted copy.
        'cart_answers': (QuestionAnswer.objects.filter(cartposition__in=carts), ('answer', 'other_answer')),
        'messages': (messages, ('bcc',)),
        'recipients': (EmailQueueToUser.objects.filter(mail__in=messages, team__isnull=True), ('email', 'error')),
    }


def speaker_photo_rows(groups: SnapshotGroups) -> list[dict]:
    profiles, _ = groups['video_speaker_profiles']
    return list(profiles.values(*SPEAKER_PHOTO_FIELDS))


def anonymize_event_records(event: Event, groups: SnapshotGroups) -> dict[str, int]:
    profiles, fields = groups['video_speaker_profiles']
    profiles.update(**dict.fromkeys(fields))
    users, _ = groups['video_users']
    video_count = users.update(profile={}, token_id=None, client_id=None, fullname=None, email=None)
    waiting, _ = groups['waiting_list']
    waiting_count = 0
    for entry in waiting.select_related('voucher').iterator():
        original_email = entry.email
        WaitingListEntry.objects.filter(pk=entry.pk).update(
            name_parts={'_legacy': ANONYMIZED_NAME},
            name_cached=ANONYMIZED_NAME,
            email=anonymized_email('waiting'),
            phone=None,
        )
        if entry.voucher_id and entry.voucher.comment:
            comment = entry.voucher.comment
            if original_email and original_email in comment:
                entry.voucher.comment = comment.replace(original_email, ANONYMIZED_NAME)
                entry.voucher.save(update_fields=['comment'])
            elif '@' in comment:
                entry.voucher.comment = '█'
                entry.voucher.save(update_fields=['comment'])
        waiting_count += 1
    voucher_logs, _ = groups['voucher_logs']
    for log_entry in voucher_logs.exclude(data=''):
        shred_log_fields(log_entry, banlist=['email', 'name', 'name_parts', 'phone'])
    carts, _ = groups['carts']
    cart_count = 0
    for cart in carts.iterator():
        carts.filter(pk=cart.pk).update(
            attendee_name_parts={},
            attendee_name_cached=None,
            attendee_email=None,
            city=None,
            company=None,
            job_title=None,
            street=None,
            zipcode=None,
            state=None,
            country=None,
            cart_id=None,
            meta_info=clean_cart_meta_info(cart.meta_info),
        )
        cart_count += 1
    anonymize_cart_answers(event, groups)
    messages, _ = groups['messages']
    messages.exclude(bcc__isnull=True).exclude(bcc='').update(bcc='')
    recipients, _ = groups['recipients']
    mail_count = 0
    for pk in recipients.values_list('pk', flat=True).iterator():
        recipients.filter(pk=pk).update(email=anonymized_email('recipient'), error=None)
        mail_count += 1
    return {'video_users': video_count, 'waiting_list': waiting_count, 'carts': cart_count, 'recipients': mail_count}


def anonymize_cart_answers(event: Event, groups: SnapshotGroups) -> int:
    answers, _ = groups['cart_answers']
    count = 0
    for answer in answers.select_related('question').prefetch_related('options').iterator(chunk_size=100):
        new_answer, new_other = anonymized_answer_values(answer)
        values = {'answer': new_answer, 'other_answer': new_other}
        if answer.file:
            values['file'] = None
            queue_deletion(event, answer.file.name)
        elif (new_answer, new_other) == (answer.answer, answer.other_answer):
            continue
        QuestionAnswer.objects.filter(pk=answer.pk).update(**values)
        count += 1
    return count


def flush_pending_file_deletions(run: EventAnonymizationRun) -> None:
    if not run.pending_file_deletions:
        return
    storage = Invoice._meta.get_field('file').storage
    for path in tuple(run.pending_file_deletions):
        storage.delete(path)
        with transaction.atomic():
            locked_run = EventAnonymizationRun.objects.select_for_update().get(pk=run.pk)
            locked_run.pending_file_deletions = [
                pending for pending in locked_run.pending_file_deletions if pending != path
            ]
            locked_run.save(update_fields=['pending_file_deletions'])
            run.pending_file_deletions = locked_run.pending_file_deletions


def snapshot_order(run: EventAnonymizationRun, order: Order, anonymizers: dict[str, BaseTicketingAnonymizer]) -> None:
    """
    Keep the data that the anonymizers are about to remove in the run's encrypted copy.

    An order that is not anonymized yet gets a new part. An order that an older version anonymized keeps its
    part, and only the anonymizers and groups that part lacks are added, read from data the older version
    left unchanged. An anonymized order without a part was anonymized on its own before the run, so it has
    no original data to keep.
    """
    try:
        if not order.is_anonymized:
            for handler in anonymizers.values():
                handler.snapshot_files = SnapshotFiles(run, order.pk)
            data = {identifier: handler.snapshot(order) for identifier, handler in anonymizers.items()}
            save_part(run, order.pk, data)
            return
        if not part_exists(run, order.pk):
            return
        existing = read_part(run, order.pk)
        additions = {}
        for identifier, handler in anonymizers.items():
            stored = existing.get(identifier)
            if stored is not None:
                try:
                    groups = handler.snapshot_groups(order)
                except ValidationError:
                    # The anonymizer keeps its own snapshot format, which cannot be extended group by group.
                    continue
                if not isinstance(stored, dict) or groups.keys() <= stored.keys():
                    continue
            if stored is None:
                # Only an anonymizer that is new to this copy may keep copies of the files it removes.
                handler.snapshot_files = SnapshotFiles(run, order.pk)
            additions[identifier] = handler.snapshot(order)
        if additions:
            update_part(run, order.pk, additions)
    finally:
        for handler in anonymizers.values():
            handler.snapshot_files = None


def process_order_ids(
    event: Event,
    run: EventAnonymizationRun,
    anonymizers: dict[str, BaseTicketingAnonymizer],
    order_ids: list[int],
) -> tuple[EventAnonymizationRun, bool]:
    for pk in order_ids:
        with transaction.atomic():
            locked_event = Event.objects.select_for_update().get(pk=event.pk)
            check_anonymization_deadline(locked_event, run)
            run = EventAnonymizationRun.objects.select_for_update().get(pk=run.pk)
            if run.status == run.Status.COMPLETED:
                return run, True
            order = Order.objects.select_for_update().filter(event=event, pk=pk).first()
            if order and (not order.is_anonymized or order.anonymization_version < ANONYMIZATION_VERSION):
                if should_save_snapshot(run):
                    snapshot_order(run, order, anonymizers)
                pending_deletions: list[str] = []
                apply_ticketing_anonymizers(order, anonymizers, pending_deletions)
                for identifier in anonymizers:
                    run.counts[identifier] = run.counts.get(identifier, 0) + 1
                if pending_deletions:
                    run.pending_file_deletions = [*run.pending_file_deletions, *pending_deletions]
            if pk > run.last_order_id:
                run.last_order_id = pk
            run.status = run.Status.RUNNING
            run.error = ''
            run.finished = None
            run.save()
        flush_pending_file_deletions(run)
    return run, False


class AnonymizationTask(EventTask):
    def on_failure(self, exc, task_id, args, kwargs, einfo):
        event_id = kwargs.get('event_id') or kwargs.get('event') or args[0]
        with scope(event=event_id):
            runs = EventAnonymizationRun.objects.filter(event_id=event_id, status=EventAnonymizationRun.Status.RUNNING)
            if kwargs.get('run_id') is not None:
                runs = runs.filter(pk=kwargs['run_id'])
            runs.update(status=EventAnonymizationRun.Status.FAILED, error=type(exc).__name__, finished=now())
        super().on_failure(exc, task_id, args, kwargs, einfo)


@app.task(base=AnonymizationTask, acks_late=True, reject_on_worker_lost=True)
def anonymize_event(event: Event, trigger: str, user: int | None = None, *, run_id: int | None = None) -> int | None:
    trigger = EventAnonymizationRun.Trigger(trigger)
    with scope(event=event, organizer=event.organizer):
        if run_id is not None:
            run = EventAnonymizationRun.objects.filter(event=event, pk=run_id, trigger=trigger).first()
            if run is None:
                return None
            if run.status == run.Status.COMPLETED:
                return run.pk
        else:
            with transaction.atomic():
                locked_event = Event.objects.select_for_update().get(pk=event.pk)
                existing_run = EventAnonymizationRun.objects.filter(event=event).first()
                if existing_run and existing_run.status == existing_run.Status.COMPLETED:
                    return existing_run.pk
                if existing_run is not None:
                    check_anonymization_deadline(locked_event, existing_run)
                elif trigger == EventAnonymizationRun.Trigger.AUTOMATIC:
                    lock_event_end(locked_event)
                    check_automatic_retention_deadline(locked_event)
                else:
                    lock_event_end(locked_event)
                    check_event_end(locked_event)
                run, _created = EventAnonymizationRun.objects.get_or_create(
                    event=event, defaults={'trigger': trigger, 'requested_by_id': user}
                )
        mark_anonymization_run_active(run.pk)
        stop_heartbeat = threading.Event()

        def _heartbeat() -> None:
            while not stop_heartbeat.wait(ANONYMIZATION_RUN_HEARTBEAT_INTERVAL):
                mark_anonymization_run_active(run.pk)

        heartbeat = threading.Thread(target=_heartbeat, daemon=True)
        heartbeat.start()
        try:
            with transaction.atomic():
                run = EventAnonymizationRun.objects.select_for_update().get(pk=run.pk)
                if run.status == run.Status.COMPLETED:
                    return run.pk
                initialize_snapshot(run)
            anonymizers = event.get_ticketing_anonymizers()
            flush_pending_file_deletions(run)
            while True:
                ids = list(
                    Order.objects.filter(event=event, pk__gt=run.last_order_id)
                    .order_by('pk')
                    .values_list('pk', flat=True)[:100]
                )
                if not ids:
                    ids = list(
                        unanonymized_orders(event)
                        .filter(pk__lte=run.last_order_id)
                        .order_by('pk')
                        .values_list('pk', flat=True)[:100]
                    )
                if ids:
                    mark_anonymization_run_active(run.pk)
                    run, completed = process_order_ids(event, run, anonymizers, ids)
                    if completed:
                        return run.pk
                    continue
                flush_pending_file_deletions(run)
                # Orders are created and imported under the event lock, so taking it here means the check below
                # cannot pass while an order is still being committed.
                with event.lock(blocking=True, blocking_timeout=30), transaction.atomic():
                    locked_event = Event.objects.select_for_update().get(pk=event.pk)
                    check_anonymization_deadline(locked_event, run)
                    run = EventAnonymizationRun.objects.select_for_update().get(pk=run.pk)
                    if run.status == run.Status.COMPLETED:
                        return run.pk
                    if unanonymized_orders(event).exists() or run.pending_file_deletions:
                        continue
                    groups = event_record_groups(locked_event, now())
                    # Drain expired uploads before completing the run. Their text remains available
                    # for the event snapshot. Failed storage operations resume from the run journal.
                    uploads = groups['cart_answers'][0].exclude(file='').exclude(file__isnull=True)
                    paths = list(uploads.select_for_update().values_list('file', flat=True))
                    if paths:
                        should_save_snapshot(run)
                        run.pending_file_deletions = paths
                        run.save(update_fields=['pending_file_deletions'])
                        uploads.filter(file__in=paths).update(file=None)
                        continue
                    if should_save_snapshot(run):
                        # The files stay until the copy expires, so a restore can bring them back.
                        save_part(run, EVENT_PART, snapshot_rows(groups))
                    else:
                        delete_speaker_photos_on_commit(speaker_photo_rows(groups))
                    run.counts.update(anonymize_event_records(locked_event, groups))
                    run.records_version = ANONYMIZATION_VERSION
                    run.status = run.Status.COMPLETED
                    run.finished = now()
                    run.error = ''
                    run.save()
                    locked_event.log_action(
                        'eventyay.event.ticketing_data.anonymized', data=run.counts, user=run.requested_by
                    )
                    return run.pk
        finally:
            stop_heartbeat.set()
            heartbeat.join(timeout=1)
            clear_anonymization_run_active(run.pk)


def _queue_recovered_run(event_id: int, run_pk: int, trigger: str, user_id: int | None) -> None:
    try:
        anonymize_event.apply_async(args=(event_id, trigger, user_id), kwargs={'run_id': run_pk})
    except BrokerOperationalError:
        logger.exception('Could not re-queue stalled anonymization run %s for event %s', run_pk, event_id)
        clear_anonymization_run_active(run_pk)
        with scope(event=event_id):
            EventAnonymizationRun.objects.filter(pk=run_pk, status=EventAnonymizationRun.Status.RUNNING).update(
                status=EventAnonymizationRun.Status.FAILED, error='QueueUnavailable', finished=now()
            )


def claim_stalled_anonymization_run(event_id: int, run_pk: int) -> bool:
    with scope(event=event_id), transaction.atomic():
        # Match EventAnonymize.form_valid lock order so manual resume and recovery serialize cleanly.
        Event.objects.select_for_update().filter(pk=event_id).first()
        run = EventAnonymizationRun.objects.select_for_update().filter(pk=run_pk).first()
        if run is None or not is_anonymization_run_stalled(run):
            return False
        run.started = now()
        run.save(update_fields=['started'])
        mark_anonymization_run_active(run.pk, timeout=ANONYMIZATION_RUN_QUEUE_TIMEOUT)
        transaction.on_commit(partial(_queue_recovered_run, run.event_id, run.pk, run.trigger, run.requested_by_id))
        return True


@receiver(periodic_task, dispatch_uid='event_anonymization.recover_stalled')
@minimum_interval(minutes_after_success=5)
def recover_stalled_anonymization_runs(sender, **kwargs) -> None:
    cutoff = now() - ANONYMIZATION_RUN_STALL_GRACE
    with scopes_disabled():
        candidates = list(
            EventAnonymizationRun.objects.filter(
                trigger=EventAnonymizationRun.Trigger.MANUAL,
                status=EventAnonymizationRun.Status.RUNNING,
                started__lte=cutoff,
            ).values_list('event_id', 'pk')
        )
    for event_id, run_pk in candidates:
        claim_stalled_anonymization_run(event_id, run_pk)


def restore_snapshot(event: Event, run_id: int, user: User) -> None:
    try:
        with (
            scope(event=event, organizer=event.organizer),
            event.lock(blocking=True, blocking_timeout=30),
            ExitStack() as rollback,
        ):
            with transaction.atomic():
                run = EventAnonymizationRun.objects.select_for_update().get(pk=run_id, event=event)
                if run.status != run.Status.COMPLETED or run.restored_at or not snapshot_is_live(run):
                    raise ValidationError(_('This run has no encrypted copy available to restore.'))

                parts = EventAnonymizationSnapshotPart.objects.filter(run=run)
                if not parts.filter(order_id=EVENT_PART).exists():
                    raise ValidationError(_('The encrypted copy is incomplete.'))
                handlers = event.get_ticketing_anonymizers()
                for order_id in (
                    parts.exclude(order_id=EVENT_PART)
                    .order_by('order_id')
                    .values_list('order_id', flat=True)
                    .iterator(chunk_size=100)
                ):
                    order = Order.objects.select_for_update().filter(event=event, pk=order_id).first()
                    if order is None:
                        continue
                    data = read_part(run, order_id)
                    if data.keys() - handlers.keys():
                        raise ValidationError(_('Install the plugins used to create this copy before restoring it.'))
                    for identifier, snapshot in data.items():
                        handlers[identifier].snapshot_files = SnapshotFiles(run, order_id, rollback)
                        try:
                            handlers[identifier].restore(order, snapshot)
                        finally:
                            handlers[identifier].snapshot_files = None
                    Order.objects.filter(event=event, pk=order.pk).update(
                        is_anonymized=False, anonymization_version=0, last_modified=now()
                    )
                event_data = read_part(run, EVENT_PART)
                event_groups = event_record_groups(event, now(), restoring=True)
                restore_rows(groups_for_snapshot(event_groups, event_data), event_data)
                fill_profile_names_from_restored_accounts(event_groups, event_data)
                if not snapshot_is_live(run):
                    raise ValidationError(_('The encrypted copy expired during restoration.'))
                run.restored_at = now()
                run.snapshot_key = ''
                run.save(update_fields=['restored_at', 'snapshot_key'])
                ticketing_data_restored.send(sender=event, run=run)
                event.log_action('eventyay.event.ticketing_data.restored', user=user, data={'run': run.pk})
                transaction.on_commit(lambda: purge_snapshot(event.pk, run.pk), robust=True)
            rollback.pop_all()
    except IntegrityError:
        raise ValidationError(_('Existing records conflict with the original ticketing data.')) from None
