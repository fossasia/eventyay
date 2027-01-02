import datetime as dt

from django.db import transaction
from django.dispatch import receiver
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from eventyay.agenda.tasks import export_schedule_html
from eventyay.base.models import CachedFile, Event
from eventyay.base.models.mail import MailTemplateRoles
from eventyay.base.signals import periodic_task
from eventyay.celery_app import app


@app.task(name='eventyay.event.periodic_event_services')
def task_periodic_event_services(event_id=None, *, event_slug=None):
    with scopes_disabled(), transaction.atomic():
        if event_id is None or isinstance(event_id, str):
            # Older workers queued slugs. Only honor an unambiguous legacy
            # task; the next periodic run will enqueue event IDs instead.
            slug = event_slug if event_id is None else event_id
            if not slug:
                return
            matches = list(Event.objects.filter(slug=slug).values_list('pk', flat=True)[:2])
            if len(matches) != 1:
                return
            event_id = matches[0]

        event = (
            Event.objects.select_for_update(of=('self',))
            .filter(pk=event_id)
            .select_related('cfp')
            .prefetch_related('_settings_objects')
            .first()
        )
        if not event:
            return

        # Read the event-local flags from the database after locking the event.
        # The Hierarkey cache is invalidated on commit, so it alone is not
        # sufficient to guard an overlapping worker at the lock boundary.
        sent_flags = {setting.key for setting in event._settings_objects.all() if setting.value == 'True'}

        _now = now()
        pending_mails = []
        with scope(event=event):
            if 'sent_mail_event_created' not in sent_flags:
                earliest_log_time = event.log_entries.values_list('timestamp', flat=True).last()
                if earliest_log_time is not None and dt.timedelta(0) <= _now - earliest_log_time <= dt.timedelta(
                    days=1
                ):
                    mails = event.create_orga_notice_mails(MailTemplateRoles.EVENT_CREATED, stats=True)
                    if mails:
                        event.settings.sent_mail_event_created = True
                        pending_mails.extend(mails)

            if (
                'sent_mail_cfp_closed' not in sent_flags
                and hasattr(event, 'cfp')
                and event.cfp.deadline
                and dt.timedelta(0) <= (_now - event.cfp.deadline) <= dt.timedelta(days=1)
            ):
                mails = event.create_orga_notice_mails(MailTemplateRoles.CFP_CLOSED, stats=True)
                if mails:
                    event.settings.sent_mail_cfp_closed = True
                    pending_mails.extend(mails)

            if (
                'sent_mail_event_over' not in sent_flags
                and event.date_to
                and (dt.timedelta(days=1) <= (_now - event.date_to) <= dt.timedelta(days=3))
                and event.current_schedule
                and event.current_schedule.talks.filter(is_visible=True).count()
            ):
                mails = event.create_orga_notice_mails(MailTemplateRoles.EVENT_OVER, stats=True)
                if mails:
                    event.settings.sent_mail_event_over = True
                    pending_mails.extend(mails)

    # The durable mail rows and sent flags are committed together before
    # delivery, so the next periodic worker cannot create duplicates.
    if pending_mails:
        event.deliver_orga_mails(pending_mails)


@app.task(name='eventyay.event.periodic_schedule_export')
def task_periodic_schedule_export(event_slug):
    from eventyay.agenda.management.commands.export_schedule_html import (
        get_export_zip_path,
    )

    with scopes_disabled():
        event = Event.objects.filter(slug=event_slug).prefetch_related('_settings_objects').first()
    with scope(event=event):
        if not event.get_feature_flag('export_html_on_release'):
            return
        zip_path = get_export_zip_path(event)
        last_time = event.cache.get('last_schedule_rebuild')
        _now = now()
        if last_time and _now - last_time < dt.timedelta(hours=1):
            return
        pending_rebuild = event.settings.get('schedule_export_rebuild_pending')
        should_rebuild_schedule = event.cache.get('rebuild_schedule_export') or pending_rebuild or not zip_path.exists()
        if should_rebuild_schedule:
            event.cache.delete('rebuild_schedule_export')
            event.cache.set('last_schedule_rebuild', _now, None)
            export_schedule_html.apply_async(kwargs={'event_id': event.id}, ignore_result=True)


@receiver(periodic_task)
def periodic_event_services(sender, **kwargs):
    with scopes_disabled():
        events = list(
            Event.objects.prefetch_related(
                '_settings_objects',
                'review_phases',
            )
        )
    for event in events:
        with scope(event=event):
            task_periodic_event_services.apply_async(args=(event.pk,), ignore_result=True)
            if event.get_feature_flag('export_html_on_release') and event.current_schedule:
                task_periodic_schedule_export.apply_async(args=(event.slug,), ignore_result=True)
            event.update_review_phase()


@receiver(signal=periodic_task)
def clean_cached_files(sender, **kwargs):
    for cf in CachedFile.objects.filter(expires__lt=now()):
        cf.delete()
