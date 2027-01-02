import logging
from datetime import timedelta, timezone as dt_timezone
from pathlib import Path
from smtplib import SMTPException

from celery.exceptions import CeleryError, MaxRetriesExceededError
from django.core.files.storage import default_storage
from django.db import DatabaseError, OperationalError, transaction
from django.db.models import F, Q
from django.dispatch import receiver
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled
from kombu.exceptions import KombuError

from eventyay.base.entitlements import record_usage
from eventyay.base.models import Event, Organizer, SpeakerProfile, Submission, SubmissionStates, User
from eventyay.base.models.draft_reminder import (
    DraftReminderBatch,
    DraftReminderBatchStatus,
    DraftReminderRecipient,
    DraftReminderRecipientStatus,
)
from eventyay.base.models.mail import MailTemplate
from eventyay.base.operational_logging import OUTCOME_FAILURE, OUTCOME_SUCCESS, log_event
from eventyay.base.signals import periodic_task
from eventyay.celery_app import app
from eventyay.common.image import process_image
from eventyay.common.mail import RETRY_ERRNOS, RETRY_SMTP_CODES, SendMailException
from eventyay.helpers.periodic import minimum_interval
from eventyay.mail.context import preloaded_speaker_names, speaker_names_for


logger = logging.getLogger(__name__)


class DraftReminderTransportError(SendMailException):
    """Raised for transient mail transport errors during draft reminder dispatch to trigger Celery retry."""

    pass


@app.task(name='pretalx.process_image')
def task_process_image(*, model: str, pk: int, field: str, generate_thumbnail: bool):
    models = {
        'Event': Event,
        'Submission': Submission,
        'User': User,
        'Speakerprofile': SpeakerProfile,
    }
    if model not in models:
        return

    with scopes_disabled():
        instance = models[model].objects.filter(pk=pk).first()
        if not instance:
            return

        image = getattr(instance, field, None)
        if not image:
            return

        if not process_image(image=image, generate_thumbnail=generate_thumbnail):
            logger.error('Could not process image %s', image.name)


@app.task(name='pretalx.cleanup_file')
def task_cleanup_file(*, model: str, pk: int, field: str, path: str):
    models = {
        'Event': Event,
        'Submission': Submission,
        'User': User,
        'Speakerprofile': SpeakerProfile,
    }
    if model not in models:
        return

    with scopes_disabled():
        instance = models[model].objects.filter(pk=pk).first()
        if not instance:
            return

        file = getattr(instance, field, None)
        if file and file.path == path:
            # The save action that triggered this task did not go through and the file
            # is still in use, so we should not delete it.
            return

        real_path = Path(path)
        if real_path.exists():
            try:
                default_storage.delete(path)
            except OSError:  # pragma: no cover
                logger.error('Deleting file %s failed.', path)


@app.task(
    bind=True, name='eventyay.common.send_scheduled_queuedmail', max_retries=3, default_retry_delay=60, acks_late=True
)
def send_scheduled_queuedmail(self, mail_pk: int):
    """
    Celery task to send a specific QueuedMail at its scheduled time.

    Dispatched with eta=scheduled_at from orga compose views, bypassing the
    minimum_interval throttle on the periodic poller. Uses select_for_update to
    claim the row exclusively and prevent double-send with the poller fallback.
    """

    from eventyay.base.models.mail import QueuedMail
    from eventyay.common.exceptions import SendMailException

    try:
        with scopes_disabled(), transaction.atomic():
            mail = (
                QueuedMail.objects
                .select_for_update(skip_locked=True)
                .filter(pk=mail_pk, sent__isnull=True, is_draft=False)
                .first()
            )

            if mail is None:
                logger.debug(
                    "[ScheduledMail] QueuedMail ID %s: not found, already sent, or locked. Skipping.",
                    mail_pk,
                )
                return

            current_time = now()
            if mail.scheduled_at and mail.scheduled_at > current_time:
                countdown = max(1, int((mail.scheduled_at - current_time).total_seconds()))
                logger.info(
                    "[ScheduledMail] QueuedMail ID %s: scheduled for %s, rescheduling in %s seconds.",
                    mail_pk, mail.scheduled_at, countdown,
                )
                self.retry(countdown=countdown, args=[mail_pk], throw=False)
                return

            mail.send()
            logger.info("[ScheduledMail] QueuedMail ID %s sent successfully.", mail_pk)

    except SendMailException:
        logger.exception("[ScheduledMail] Failed to send QueuedMail ID %s", mail_pk)
    except Exception as exc:
        logger.exception("[ScheduledMail] Unexpected error for QueuedMail ID %s", mail_pk)
        try:
            self.retry(exc=exc, args=[mail_pk])
        except MaxRetriesExceededError:
            log_event('mail', 'mail.send', OUTCOME_FAILURE, error_code='retries_exhausted')
            logger.error('[ScheduledMail] Max retries exceeded for QueuedMail ID %s', mail_pk)


@app.task(name='eventyay.common.tasks.send_periodic_signal')
def send_periodic_signal():
    """
    Celery task that sends the canonical ``periodic_task`` signal.

    This task is intended to be run periodically by Celery beat (for example,
    via django-celery-beat's DatabaseScheduler) and triggers all signal receivers
    listening to ``eventyay.base.signals.periodic_task``, including
    process_scheduled_emails. Receiver errors are logged and do not stop the
    remaining receivers.

    Celery beat loads this task from CELERY_BEAT_SCHEDULE with a one-minute
    interval.
    """
    logger.debug('Sending periodic_task signal')
    for receiver, response in periodic_task.send_robust(sender=None):
        if isinstance(response, Exception):
            log_event('core', 'periodic_task.receiver', OUTCOME_FAILURE, error_code='receiver_error')
            logger.error(
                'Periodic task receiver %s.%s failed',
                receiver.__module__,
                receiver.__name__,
                exc_info=response,
            )
    logger.debug('Periodic_task signal sent successfully')


DRAFT_REMINDER_LEASE_TIMEOUT = timedelta(minutes=5)
DRAFT_REMINDER_ABANDONED_TIMEOUT = timedelta(hours=24)
DRAFT_REMINDER_RETRY_SMTP_CODES = (*RETRY_SMTP_CODES, 451)


def reconcile_draft_reminder_batch_allowance(batch: DraftReminderBatch) -> None:
    """Record confirmed reminder deliveries once for a finalized draft reminder batch."""
    if batch.reconciled:
        return
    event = batch.event
    with transaction.atomic():
        b = DraftReminderBatch.objects.select_for_update().filter(pk=batch.pk).first()
        if not b or b.reconciled:
            batch.reconciled = True
            return

        sent_timestamps = list(
            DraftReminderRecipient.objects.filter(
                batch=b, status=DraftReminderRecipientStatus.SENT
            ).values_list('sent_at', flat=True)
        )
        if sent_timestamps:
            Organizer.objects.select_for_update().get(pk=event.organizer_id)
            source_id = b.uuid.hex
            fallback_ts = b.completed_at or b.created_at or now()
            period_buckets: dict[str, list] = {}
            for sent_at in sent_timestamps:
                effective_ts = (sent_at or fallback_ts).astimezone(dt_timezone.utc)
                period_key = f'{effective_ts.year:04d}-{effective_ts.month:02d}'
                period_buckets.setdefault(period_key, []).append(effective_ts)

            for period_key, timestamps in sorted(period_buckets.items()):
                period_occurred_at = max(timestamps)
                period_count = len(timestamps)
                record_usage(
                    event.organizer,
                    'email.bulk.monthly',
                    quantity=period_count,
                    unit='emails',
                    source_type='bulk_email',
                    source_id=source_id,
                    idempotency_key=f'bulk_mail_draft_reminders_{source_id}_{period_key}',
                    event=event,
                    occurred_at=period_occurred_at,
                    metadata={
                        'batch_uuid': source_id,
                        'batch_created_at': b.created_at.isoformat() if b.created_at else None,
                        'accounting_period': period_key,
                        'occurred_at': period_occurred_at.isoformat(),
                        'sent_count': period_count,
                    },
                )
        b.reconciled = True
        b.save(update_fields=['reconciled'])
        batch.reconciled = True


def finalize_draft_reminder_batch(
    batch_id: int,
    *,
    terminal_status_on_incomplete: DraftReminderBatchStatus | None = None,
    mark_pending_failed: bool = False,
) -> DraftReminderBatch | None:
    """
    Finalize a draft reminder batch if no worker holds a live delivery lease.

    Expired SENDING leases transition to UNCONFIRMED rather than SENT so
    unverified deliveries are never resent, never inflate confirmed sent_count,
    and never charge quota without confirmed delivery.
    """
    with transaction.atomic():
        batch = DraftReminderBatch.objects.select_for_update().filter(pk=batch_id).first()
        if not batch or batch.status not in (
            DraftReminderBatchStatus.PENDING,
            DraftReminderBatchStatus.SENDING,
        ):
            return None

        lease_cutoff = now() - DRAFT_REMINDER_LEASE_TIMEOUT
        if DraftReminderRecipient.objects.filter(
            batch=batch,
            status=DraftReminderRecipientStatus.SENDING,
            sent_at__gt=lease_cutoff,
        ).exists():
            return None

        DraftReminderRecipient.objects.filter(
            batch=batch,
            status=DraftReminderRecipientStatus.SENDING,
        ).filter(
            Q(sent_at__lte=lease_cutoff) | Q(sent_at__isnull=True)
        ).update(status=DraftReminderRecipientStatus.UNCONFIRMED)

        if mark_pending_failed:
            DraftReminderRecipient.objects.filter(
                batch=batch,
                status=DraftReminderRecipientStatus.PENDING,
            ).update(status=DraftReminderRecipientStatus.FAILED)
        elif DraftReminderRecipient.objects.filter(
            batch=batch,
            status=DraftReminderRecipientStatus.PENDING,
        ).exists():
            return None

        actual_sent = DraftReminderRecipient.objects.filter(
            batch=batch, status=DraftReminderRecipientStatus.SENT
        ).count()
        actual_failed = DraftReminderRecipient.objects.filter(
            batch=batch, status=DraftReminderRecipientStatus.FAILED
        ).count()
        actual_skipped = DraftReminderRecipient.objects.filter(
            batch=batch, status=DraftReminderRecipientStatus.SKIPPED
        ).count()
        unconfirmed_count = DraftReminderRecipient.objects.filter(
            batch=batch, status=DraftReminderRecipientStatus.UNCONFIRMED
        ).count()

        batch.sent_count = actual_sent
        batch.failed_count = actual_failed
        batch.skipped_count = actual_skipped
        if terminal_status_on_incomplete is not None:
            batch.status = terminal_status_on_incomplete
        elif batch.sent_count > 0 or (batch.failed_count == 0 and unconfirmed_count == 0):
            batch.status = DraftReminderBatchStatus.COMPLETED
        else:
            batch.status = DraftReminderBatchStatus.FAILED
        batch.completed_at = now()
        batch.save(
            update_fields=[
                'status',
                'completed_at',
                'sent_count',
                'failed_count',
                'skipped_count',
            ]
        )

    try:
        reconcile_draft_reminder_batch_allowance(batch)
    except (DatabaseError, OSError):
        logger.exception(
            'Allowance reconciliation failed for batch %s; will remain eligible for recovery retry',
            batch_id,
        )
    return batch


def purge_expired_draft_reminder_batches(retention_days: int = 7) -> int:
    """Delete reconciled terminal draft reminder batches older than the retention window."""
    cutoff_retention = now() - timedelta(days=retention_days)
    with scopes_disabled():
        event_ids = list(
            DraftReminderBatch.all_objects.filter(
                status__in=[DraftReminderBatchStatus.COMPLETED, DraftReminderBatchStatus.FAILED],
                reconciled=True,
                created_at__lt=cutoff_retention,
            )
            .order_by()
            .values_list('event_id', flat=True)
            .distinct()
        )

    deleted_batches = 0
    for event_id in event_ids:
        try:
            with scopes_disabled():
                event = Event.objects.filter(pk=event_id).first()
            if not event:
                continue
            with scope(event=event):
                _deleted_total, deleted_by_model = DraftReminderBatch.objects.filter(
                    event=event,
                    status__in=[DraftReminderBatchStatus.COMPLETED, DraftReminderBatchStatus.FAILED],
                    reconciled=True,
                    created_at__lt=cutoff_retention,
                ).delete()
                deleted_batches += deleted_by_model.get(DraftReminderBatch._meta.label, 0)
        except DatabaseError:
            logger.exception('Failed to delete old draft reminder batches for event %s', event_id)
    return deleted_batches


@receiver(periodic_task, dispatch_uid='cleanup_expired_draft_reminder_batches')
@minimum_interval(minutes_after_success=60)
def cleanup_expired_draft_reminder_batches(sender, **kwargs):
    """Periodic retention owner: purge reconciled terminal draft reminder batches older than 7 days."""
    purge_expired_draft_reminder_batches()


@receiver(periodic_task, dispatch_uid='recover_draft_reminder_batches')
@minimum_interval(minutes_after_success=5)
def recover_draft_reminder_batches(sender, **kwargs):
    """Periodic recovery owner: resume stalled batches, finalize abandoned ones, and retry reconciliation."""
    current_time = now()
    lease_cutoff = current_time - DRAFT_REMINDER_LEASE_TIMEOUT
    abandoned_cutoff = current_time - DRAFT_REMINDER_ABANDONED_TIMEOUT
    with scopes_disabled():
        stalled_ids = list(
            DraftReminderBatch.all_objects.filter(
                status__in=[
                    DraftReminderBatchStatus.PENDING,
                    DraftReminderBatchStatus.SENDING,
                ],
                created_at__lte=lease_cutoff,
            ).values_list('pk', flat=True)
        )
        unreconciled_ids = list(
            DraftReminderBatch.all_objects.filter(
                status__in=[
                    DraftReminderBatchStatus.COMPLETED,
                    DraftReminderBatchStatus.FAILED,
                ],
                reconciled=False,
            ).values_list('pk', flat=True)
        )

    for batch_id in stalled_ids:
        try:
            with scopes_disabled():
                batch = DraftReminderBatch.all_objects.select_related('event').filter(pk=batch_id).first()
            if not batch:
                continue
            with scope(event=batch.event):
                if DraftReminderRecipient.objects.filter(
                    batch=batch,
                    status=DraftReminderRecipientStatus.SENDING,
                    sent_at__gt=lease_cutoff,
                ).exists():
                    continue
                if batch.created_at < abandoned_cutoff:
                    finalize_draft_reminder_batch(
                        batch.pk,
                        terminal_status_on_incomplete=DraftReminderBatchStatus.FAILED,
                        mark_pending_failed=True,
                    )
                elif DraftReminderRecipient.objects.filter(
                    batch=batch,
                    status=DraftReminderRecipientStatus.PENDING,
                ).exists():
                    send_draft_reminder_batch.apply_async(args=[batch.pk])
                else:
                    finalize_draft_reminder_batch(batch.pk)
        except (DatabaseError, KombuError, CeleryError, OSError):
            logger.exception('Failed periodic recovery for stalled draft reminder batch %s', batch_id)

    for batch_id in unreconciled_ids:
        try:
            with scopes_disabled():
                batch = DraftReminderBatch.all_objects.select_related('event').filter(pk=batch_id).first()
            if not batch:
                continue
            with scope(event=batch.event):
                reconcile_draft_reminder_batch_allowance(batch)
        except (DatabaseError, OSError):
            logger.exception('Failed periodic allowance reconciliation for draft reminder batch %s', batch_id)


@app.task(
    bind=True,
    name='eventyay.common.send_draft_reminder_batch',
    max_retries=3,
    default_retry_delay=60,
    acks_late=True,
    reject_on_worker_lost=True,
)
def send_draft_reminder_batch(self, batch_id: int):
    """Processes a draft reminder batch with crash-safe idempotency and privacy guarantees."""
    try:
        # Cross-event bootstrap lookup to identify the event
        with scopes_disabled():
            batch = DraftReminderBatch.all_objects.filter(pk=batch_id).first()
            if not batch:
                return
            event = batch.event

        with scope(event=event):
            with transaction.atomic():
                batch = (
                    DraftReminderBatch.objects
                    .select_for_update(skip_locked=True)
                    .filter(
                        pk=batch_id,
                        status__in=[
                            DraftReminderBatchStatus.PENDING,
                            DraftReminderBatchStatus.SENDING,
                        ],
                    )
                    .first()
                )
                if not batch:
                    return

                batch.status = DraftReminderBatchStatus.SENDING
                batch.save(update_fields=['status'])

            template = MailTemplate(
                event=event,
                subject=batch.subject,
                text=batch.text,
            )

            pending_rows = list(
                DraftReminderRecipient.objects
                .filter(batch=batch, status=DraftReminderRecipientStatus.PENDING)
                .values_list('pk', 'user_id', 'submission_id')
            )
            pending_recipient_ids = [pk for pk, _user_id, _sub_id in pending_rows]
            preload_user_ids = {user_id for _pk, user_id, _sub_id in pending_rows if user_id is not None}
            pending_submission_ids = {sub_id for _pk, _user_id, sub_id in pending_rows if sub_id is not None}
            if pending_submission_ids:
                preload_user_ids.update(
                    Submission.speakers.through.objects
                    .filter(submission_id__in=pending_submission_ids)
                    .values_list('user_id', flat=True)
                )

            had_retryable_error = False
            with preloaded_speaker_names(speaker_names_for(event, preload_user_ids)):
                for recipient_id in pending_recipient_ids:
                    # 1. Claim recipient and commit SENDING state to DB before SMTP network call
                    with transaction.atomic():
                        b = DraftReminderBatch.objects.select_for_update().get(pk=batch_id)
                        if b.status != DraftReminderBatchStatus.SENDING:
                            return

                        recipient = (
                            DraftReminderRecipient.objects
                            .select_for_update(of=('self',), skip_locked=True)
                            .filter(batch=b, pk=recipient_id, status=DraftReminderRecipientStatus.PENDING)
                            .select_related('user')
                            .first()
                        )
                        if not recipient:
                            continue

                        sub = (
                            Submission.all_objects
                            .select_for_update()
                            .filter(pk=recipient.submission_id)
                            .first()
                        )
                        # Recheck submission state, valid email address, and speaker association atomically
                        if (
                            not sub
                            or sub.state != SubmissionStates.DRAFT
                            or not recipient.user
                            or not (recipient.user.email or '').strip()
                            or not sub.speakers.filter(pk=recipient.user_id).exists()
                        ):
                            recipient.status = DraftReminderRecipientStatus.SKIPPED
                            recipient.save(update_fields=['status'])
                            DraftReminderBatch.objects.filter(pk=batch_id).update(
                                skipped_count=F('skipped_count') + 1
                            )
                            continue

                        # Prepare message before committing SENDING so template errors do not leave recipient in SENDING
                        try:
                            mail = template.to_mail(
                                user=recipient.user,
                                event=event,
                                locale=sub.get_email_locale(recipient.user.locale),
                                context_kwargs={
                                    'submission': sub,
                                    'user': recipient.user,
                                },
                                skip_queue=False,
                                commit=False,
                            )
                        except SendMailException:
                            sanitized_err = 'SendMailException: render failed'
                            recipient.status = DraftReminderRecipientStatus.FAILED
                            recipient.error = sanitized_err
                            recipient.sent_at = None
                            recipient.save(update_fields=['status', 'error', 'sent_at'])
                            DraftReminderBatch.objects.filter(pk=batch_id).update(
                                failed_count=F('failed_count') + 1
                            )
                            logger.warning(
                                '[DraftReminder] Rendering failure for recipient %s in batch %s: %s',
                                recipient.pk,
                                batch_id,
                                sanitized_err,
                            )
                            continue

                        # Record SENDING intent with live delivery lease immediately before SMTP dispatch
                        recipient.status = DraftReminderRecipientStatus.SENDING
                        recipient.sent_at = now()
                        recipient.save(update_fields=['status', 'sent_at'])

                    # 2. Dispatch SMTP email outside the database lock
                    try:
                        # Direct synchronous send within worker thread: sensitive=True redacts logs and exceptions
                        delivered = mail.send(synchronous=True, sensitive=True)
                    except (SendMailException, SMTPException, OSError) as exc:
                        cause = getattr(exc, '__cause__', None) or exc
                        smtp_code = getattr(exc, 'smtp_code', None) or getattr(cause, 'smtp_code', None)
                        errno = getattr(exc, 'errno', None) or getattr(cause, 'errno', None)
                        is_retryable = (
                            (
                                smtp_code in DRAFT_REMINDER_RETRY_SMTP_CODES
                                or (isinstance(smtp_code, int) and 400 <= smtp_code < 500)
                            )
                            or errno in RETRY_ERRNOS
                        )
                        with transaction.atomic():
                            DraftReminderBatch.objects.select_for_update().filter(pk=batch_id).first()
                            if is_retryable:
                                DraftReminderRecipient.objects.filter(
                                    pk=recipient.pk,
                                    status=DraftReminderRecipientStatus.SENDING,
                                ).update(
                                    status=DraftReminderRecipientStatus.PENDING,
                                    sent_at=None,
                                )
                                logger.warning(
                                    '[DraftReminder] Transient transport error for recipient %s in batch %s: %s',
                                    recipient.pk,
                                    batch_id,
                                    type(exc).__name__,
                                )
                                had_retryable_error = True
                            else:
                                sanitized_err = f'{type(exc).__name__}: delivery failed'
                                updated = DraftReminderRecipient.objects.filter(
                                    pk=recipient.pk,
                                    status=DraftReminderRecipientStatus.SENDING,
                                ).update(
                                    status=DraftReminderRecipientStatus.FAILED,
                                    error=sanitized_err,
                                    sent_at=None,
                                )
                                if updated:
                                    DraftReminderBatch.objects.filter(pk=batch_id).update(
                                        failed_count=F('failed_count') + 1
                                    )
                                logger.warning(
                                    '[DraftReminder] Permanent delivery failure for recipient %s in batch %s: %s',
                                    recipient.pk,
                                    batch_id,
                                    sanitized_err,
                                )
                        continue

                    # 3. Confirm SENT delivery status conditionally (or SKIPPED if filtered before backend)
                    with transaction.atomic():
                        DraftReminderBatch.objects.select_for_update().filter(pk=batch_id).first()
                        if delivered is False:
                            updated = DraftReminderRecipient.objects.filter(
                                pk=recipient.pk,
                                status=DraftReminderRecipientStatus.SENDING,
                            ).update(
                                status=DraftReminderRecipientStatus.SKIPPED,
                                sent_at=None,
                            )
                            if updated:
                                DraftReminderBatch.objects.filter(pk=batch_id).update(
                                    skipped_count=F('skipped_count') + 1
                                )
                        else:
                            updated = DraftReminderRecipient.objects.filter(
                                pk=recipient.pk,
                                status=DraftReminderRecipientStatus.SENDING,
                            ).update(
                                status=DraftReminderRecipientStatus.SENT,
                                sent_at=now(),
                            )
                            if updated:
                                DraftReminderBatch.objects.filter(pk=batch_id).update(
                                    sent_count=F('sent_count') + 1
                                )

            if had_retryable_error:
                raise DraftReminderTransportError(
                    f'Transient mail transport failure encountered for batch {batch_id}'
                )

            finalized_batch = finalize_draft_reminder_batch(batch_id)
            if not finalized_batch:
                return

        outcome = OUTCOME_SUCCESS if finalized_batch.sent_count > 0 else OUTCOME_FAILURE
        log_event(
            'mail',
            'mail.draft_reminder_batch',
            outcome,
            event_id=event.pk,
            object_id=batch_id,
            recipient_count=finalized_batch.sent_count,
        )

    except (DraftReminderTransportError, OperationalError) as exc:
        logger.warning('[DraftReminder] Retryable error for batch %s (%s)', batch_id, type(exc).__name__)
        try:
            if self.request.retries >= self.max_retries:
                raise MaxRetriesExceededError()
            self.retry(exc=exc, args=[batch_id])
        except MaxRetriesExceededError:
            with scopes_disabled():
                batch = DraftReminderBatch.all_objects.filter(pk=batch_id).first()
                event = batch.event if batch else None
            if batch and event:
                with scope(event=event):
                    finalize_draft_reminder_batch(
                        batch_id,
                        terminal_status_on_incomplete=DraftReminderBatchStatus.FAILED,
                        mark_pending_failed=True,
                    )
            log_event('mail', 'mail.draft_reminder_batch', OUTCOME_FAILURE, error_code='retries_exhausted')
            logger.error('[DraftReminder] Max retries exceeded for batch ID %s', batch_id)
