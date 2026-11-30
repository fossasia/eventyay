import logging
from pathlib import Path

from celery.exceptions import MaxRetriesExceededError
from django.core.files.storage import default_storage
from django.db import transaction
from django.utils.timezone import now
from django_scopes import scopes_disabled

from eventyay.base.models import Event, Submission, User
from eventyay.base.operational_logging import OUTCOME_FAILURE, log_event
from eventyay.base.services.user import sync_platform_profile_to_video_users
from eventyay.base.signals import periodic_task
from eventyay.celery_app import app
from eventyay.common.image import process_image


logger = logging.getLogger(__name__)


@app.task(name='pretalx.process_image')
def task_process_image(*, model: str, pk: int, field: str, generate_thumbnail: bool):
    models = {
        'Event': Event,
        'Submission': Submission,
        'User': User,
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
            return

        if model == 'User' and field == 'profile_picture' and instance.event_id is None:
            with transaction.atomic():
                locked_user = (
                    User.objects.select_for_update()
                    .filter(pk=pk, event__isnull=True, deleted=False)
                    .first()
                )
                if locked_user and locked_user.has_profile_picture:
                    pic_url = locked_user.get_profile_picture_url()
                    if pic_url:
                        profile = dict(locked_user.profile or {}) if isinstance(locked_user.profile, dict) else {}
                        if profile.get('avatar') != {'url': pic_url}:
                            profile['avatar'] = {'url': pic_url}
                            locked_user.profile = profile
                            locked_user.save(update_fields=['profile'])
                        sync_platform_profile_to_video_users(locked_user)


@app.task(name='pretalx.cleanup_file')
def task_cleanup_file(*, model: str, pk: int, field: str, path: str):
    models = {
        'Event': Event,
        'Submission': Submission,
        'User': User,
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
