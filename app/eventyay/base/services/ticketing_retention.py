from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from zoneinfo import ZoneInfo

from django.core.mail import EmailMessage
from django.db import transaction
from django.db.models import Q
from django.dispatch import receiver
from django.utils.formats import date_format
from django.utils.timezone import localtime, now
from django.utils.translation import gettext as _
from django.utils.translation import override
from django_scopes import scope

from eventyay.base.models import Event, EventAnonymizationRun, EventDataRetention, Invoice, Order, OrderPosition, User
from eventyay.base.services.event_anonymization import (
    ANONYMIZATION_RUN_QUEUE_TIMEOUT,
    anonymize_event,
    is_anonymization_run_stalled,
    mark_anonymization_run_active,
    ticketing_retention_dates,
)
from eventyay.base.settings import GlobalSettingsObject
from eventyay.base.signals import periodic_task, ticketing_data_restored
from eventyay.celery_app import app
from eventyay.helpers.periodic import minimum_interval
from eventyay.helpers.urls import build_absolute_uri


def retention_dates(event: Event, policy: EventDataRetention) -> tuple[datetime | None, datetime | None]:
    return ticketing_retention_dates(event, policy)


def retention_recipients(event: Event) -> list[str]:
    return list(
        User.objects.filter(
            Q(teams__all_events=True) | Q(teams__limit_events=event),
            teams__organizer=event.organizer,
            teams__is_core_team=True,
            is_active=True,
        )
        .exclude(email='')
        .values_list('email', flat=True)
        .distinct()
    )


def send_retention_warning(event: Event, due: datetime, final: bool) -> None:
    recipients = retention_recipients(event)
    if not recipients:
        return

    kwargs = {'event': event.slug, 'organizer': event.organizer.slug}
    with override(event.settings.locale):
        subject = _('Final reminder for ticketing anonymization') if final else _('Upcoming ticketing anonymization')
        body = _(
            'On %(due)s, buyer and attendee details will be removed from %(orders)s orders, '
            '%(positions)s tickets and %(invoices)s invoices for %(event)s. Tax rules may require '
            'you to keep complete invoices.\n\nDownload invoices: %(download)s\nPostpone: %(postpone)s'
        ) % {
            'event': event.name,
            'due': date_format(localtime(due, ZoneInfo(event.settings.timezone)), 'DATETIME_FORMAT'),
            'orders': Order.objects.filter(event=event, is_anonymized=False).count(),
            'positions': OrderPosition.all.filter(order__event=event, order__is_anonymized=False).count(),
            'invoices': Invoice.objects.filter(event=event, order__is_anonymized=False).count(),
            'download': build_absolute_uri('control:event.orders.invoice_downloads', kwargs=kwargs),
            'postpone': build_absolute_uri('control:event.retention', kwargs=kwargs) + '#postpone',
        }
        EmailMessage(subject=subject, body=body, bcc=recipients).send()


def send_retention_completion(event: Event) -> None:
    recipients = retention_recipients(event)
    if recipients:
        with override(event.settings.locale):
            EmailMessage(
                subject=_('Ticketing anonymization complete'),
                body=_('Ticketing data for %(event)s has been anonymized.') % {'event': event.name},
                bcc=recipients,
            ).send()


RETENTION_EMAIL_LEASE = timedelta(minutes=10)


def deliver_retention_email(
    event: Event, policy_id: int, field: str, value: datetime, claim_until: datetime, send: Callable[[], None]
) -> None:
    with scope(event=event, organizer=event.organizer):
        claim = EventDataRetention.objects.filter(
            pk=policy_id, enabled=True, email_claimed_until=claim_until
        )
        if now() >= claim_until or not claim.exists():
            return
        try:
            send()
        except OSError:
            claim.update(email_claimed_until=None)
            raise
        updates = {field: value, 'email_claimed_until': None}
        if field == 'completion_sent':
            updates['enabled'] = False
        claim.update(**updates)


def reserve_retention_email(
    event: Event, policy: EventDataRetention, field: str, value: datetime, send: Callable[[], None]
) -> None:
    current = now()
    if policy.email_claimed_until and policy.email_claimed_until > current:
        return
    claim_until = current + RETENTION_EMAIL_LEASE
    policy.email_claimed_until = claim_until
    policy.save(update_fields=['email_claimed_until'])
    transaction.on_commit(partial(deliver_retention_email, event, policy.pk, field, value, claim_until, send))


def complete_retention(event: Event, policy: EventDataRetention, run: EventAnonymizationRun) -> None:
    if run.trigger == EventAnonymizationRun.Trigger.AUTOMATIC and policy.completion_sent is None:
        reserve_retention_email(event, policy, 'completion_sent', now(), partial(send_retention_completion, event))
        return
    policy.enabled = False
    policy.email_claimed_until = None
    policy.save(update_fields=['enabled', 'email_claimed_until'])


@app.task(queue='longrunning', acks_late=True, reject_on_worker_lost=True)
def process_retention(event_id: int) -> None:
    with transaction.atomic():
        event = Event.objects.select_for_update().select_related('organizer').filter(pk=event_id).first()
        if event is None:
            return
        with scope(event=event, organizer=event.organizer):
            policy = EventDataRetention.objects.filter(event=event, enabled=True).first()
            if policy is None:
                return
            run = EventAnonymizationRun.objects.filter(event=event).first()
            if run and (run.trigger == run.Trigger.MANUAL or run.status == run.Status.COMPLETED):
                complete_retention(event, policy, run)
                return

            _, due = retention_dates(event, policy)
            current = now()
            if due is None:
                return
            if current < due:
                if current >= due - timedelta(days=1) and policy.final_warning_for != due:
                    reserve_retention_email(
                        event, policy, 'final_warning_for', due, partial(send_retention_warning, event, due, final=True)
                    )
                elif (
                    due - timedelta(days=GlobalSettingsObject().settings.ticketing_retention_warning_days)
                    <= current
                    < due - timedelta(days=1)
                    and policy.warning_for != due
                ):
                    reserve_retention_email(
                        event, policy, 'warning_for', due, partial(send_retention_warning, event, due, final=False)
                    )
                return
            if run is None:
                run = EventAnonymizationRun.objects.create(
                    event=event,
                    trigger=EventAnonymizationRun.Trigger.AUTOMATIC,
                    keep_trash=policy.keep_trash and GlobalSettingsObject().settings.ticketing_retention_allow_trash,
                )
                event.log_action('eventyay.event.ticketing_data.anonymization.requested')
            elif run.status == run.Status.RUNNING and not is_anonymization_run_stalled(run):
                return
            else:
                run.status = run.Status.RUNNING
                run.started = current
                run.error = ''
                run.finished = None
                run.save(update_fields=['status', 'started', 'error', 'finished'])
            mark_anonymization_run_active(run.pk, timeout=ANONYMIZATION_RUN_QUEUE_TIMEOUT)

    result = anonymize_event.apply(
        args=(event_id, EventAnonymizationRun.Trigger.AUTOMATIC), kwargs={'run_id': run.pk}, throw=False
    )
    result.maybe_throw()

    with transaction.atomic(), scope(event=event, organizer=event.organizer):
        if not Event.objects.select_for_update().filter(pk=event_id).first():
            return
        policy = EventDataRetention.objects.filter(event=event, enabled=True).first()
        completed = EventAnonymizationRun.objects.filter(pk=run.pk, status=run.Status.COMPLETED).first()
        if policy and completed:
            complete_retention(event, policy, completed)


@receiver(periodic_task, dispatch_uid='ticketing_retention.hourly')
@minimum_interval(minutes_after_success=60)
def schedule_retention(sender, **kwargs):
    for event_id in Event.objects.filter(data_retention__enabled=True).values_list('pk', flat=True).iterator():
        process_retention.delay(event_id)


@receiver(ticketing_data_restored, dispatch_uid='ticketing_retention.disable_after_restore')
def disable_retention_after_restore(sender: Event, **kwargs) -> None:
    with scope(event=sender, organizer=sender.organizer):
        EventDataRetention.objects.filter(event=sender).update(
            enabled=False,
            postponed_until=None,
            postponed_days=0,
            warning_for=None,
            final_warning_for=None,
            completion_sent=None,
            email_claimed_until=None,
        )
