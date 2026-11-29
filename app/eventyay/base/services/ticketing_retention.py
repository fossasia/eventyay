from datetime import datetime, timedelta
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
from eventyay.base.services.event_anonymization import anonymize_event, ticketing_event_end
from eventyay.base.settings import GlobalSettingsObject
from eventyay.base.signals import periodic_task, ticketing_data_restored
from eventyay.celery_app import app
from eventyay.helpers.periodic import minimum_interval
from eventyay.helpers.urls import build_absolute_uri


def retention_dates(event: Event, policy: EventDataRetention) -> tuple[datetime | None, datetime | None]:
    end = ticketing_event_end(event)
    if end is None:
        return None, None
    minimum = GlobalSettingsObject().settings.ticketing_retention_manual_min_days
    base = end + timedelta(days=max(policy.days, minimum))
    return base, max(base, policy.postponed_until or base)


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


def complete_retention(event: Event, policy: EventDataRetention, run: EventAnonymizationRun) -> None:
    if run.trigger == EventAnonymizationRun.Trigger.AUTOMATIC and policy.completion_sent is None:
        recipients = retention_recipients(event)
        if recipients:
            with override(event.settings.locale):
                EmailMessage(
                    subject=_('Ticketing anonymization complete'),
                    body=_('Ticketing data for %(event)s has been anonymized.') % {'event': event.name},
                    bcc=recipients,
                ).send()
        policy.completion_sent = now()
    policy.enabled = False
    policy.save(update_fields=['completion_sent', 'enabled'])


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
            if run and run.status == EventAnonymizationRun.Status.COMPLETED:
                complete_retention(event, policy, run)
                return
            if run and run.trigger != EventAnonymizationRun.Trigger.AUTOMATIC:
                return

            _, due = retention_dates(event, policy)
            current = now()
            if due is None:
                return
            if current < due:
                if current >= due - timedelta(days=1) and policy.final_warning_for != due:
                    send_retention_warning(event, due, final=True)
                    policy.final_warning_for = due
                    policy.save(update_fields=['final_warning_for'])
                elif (
                    due - timedelta(days=GlobalSettingsObject().settings.ticketing_retention_warning_days)
                    <= current
                    < due - timedelta(days=1)
                    and policy.warning_for != due
                ):
                    send_retention_warning(event, due, final=False)
                    policy.warning_for = due
                    policy.save(update_fields=['warning_for'])
                return
            if run is None:
                run = EventAnonymizationRun.objects.create(
                    event=event,
                    trigger=EventAnonymizationRun.Trigger.AUTOMATIC,
                    keep_trash=policy.keep_trash and GlobalSettingsObject().settings.ticketing_retention_allow_trash,
                )
                event.log_action('eventyay.event.ticketing_data.anonymization.requested')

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
            enabled=False, postponed_until=None, warning_for=None, final_warning_for=None, completion_sent=None
        )
