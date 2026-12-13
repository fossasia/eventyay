import logging

from celery.exceptions import MaxRetriesExceededError, Retry
from django.db import transaction
from django.utils.timezone import now

from eventyay.base.models import Event
from eventyay.base.operational_logging import OUTCOME_FAILURE, log_event
from eventyay.base.services.mail import claim_mail_delivery, release_mail_delivery_claim
from eventyay.base.services.tasks import ProfiledEventTask
from eventyay.celery_app import app


logger = logging.getLogger(__name__)


@app.task(base=ProfiledEventTask, bind=True, max_retries=3, default_retry_delay=60, acks_late=True)
def send_queued_mail(self, event_id: int, queued_mail_id: int):
    from eventyay.plugins.sendmail.models import EmailQueue

    if isinstance(event_id, Event):
        original_event_id = event_id.pk
        event = event_id
    else:
        original_event_id = event_id
        try:
            event = Event.objects.get(id=event_id)
        except Event.DoesNotExist:
            logger.error('[SendMail] Event ID %s not found.', event_id)
            return

    batch_key = f'emailqueue:batch:{queued_mail_id}'
    task_id = getattr(self.request, 'id', None) or ''
    claim_state = None
    try:
        # Claim/check the row briefly instead of keeping a DB transaction open across SMTP I/O,
        # so per-recipient `sent` flags commit immediately and aren't rolled back on redelivery.
        with transaction.atomic():
            qm = (
                EmailQueue.objects.select_for_update(skip_locked=True)
                .filter(pk=queued_mail_id, event=event, sent_at__isnull=True, is_draft=False)
                .first()
            )

            if qm is None:
                logger.info(
                    '[SendMail] EmailQueue ID %s: not found, already sent, or locked by another worker. Skipping.',
                    queued_mail_id,
                )
                return

            current_time = now()
            reschedule_countdown = (
                max(1, int((qm.scheduled_at - current_time).total_seconds()))
                if qm.scheduled_at and qm.scheduled_at > current_time
                else None
            )
            scheduled_at = qm.scheduled_at

        if reschedule_countdown is not None:
            logger.info(
                '[SendMail] EmailQueue ID %s: scheduled for %s, rescheduling in %s seconds.',
                queued_mail_id,
                scheduled_at,
                reschedule_countdown,
            )
            self.retry(countdown=reschedule_countdown, args=[original_event_id, queued_mail_id], throw=False)
            return

        claim_state = claim_mail_delivery(batch_key, task_id=task_id)
        if claim_state == 'in_flight':
            logger.info(
                '[SendMail] EmailQueue ID %s is currently being sent by another worker; deferring.',
                queued_mail_id,
            )
            self.retry(countdown=5, args=[original_event_id, queued_mail_id])
            return

        result = qm.send(async_send=False)

        if not result:
            logger.warning('[SendMail] EmailQueue ID %s: no recipients to send to.', queued_mail_id)
        elif not qm.sent_at:
            logger.warning('[SendMail] EmailQueue ID %s: partially sent, some recipients failed.', queued_mail_id)
        else:
            logger.info('[SendMail] EmailQueue ID %s: all emails sent successfully.', queued_mail_id)

    except Retry:
        raise
    except Exception as exc:
        logger.exception('[SendMail] Unexpected error for EmailQueue ID %s', queued_mail_id)
        if claim_state == 'claimed':
            release_mail_delivery_claim(batch_key, task_id=task_id)
            claim_state = None
        try:
            self.retry(exc=exc, args=[original_event_id, queued_mail_id])
        except MaxRetriesExceededError:
            log_event('mail', 'mail.send', OUTCOME_FAILURE, error_code='retries_exhausted', event_id=original_event_id)
            logger.error('[SendMail] Max retries exceeded for EmailQueue ID %s', queued_mail_id)
    finally:
        if claim_state == 'claimed':
            release_mail_delivery_claim(batch_key, task_id=task_id)
