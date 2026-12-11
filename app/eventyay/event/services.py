import datetime as dt

from django.dispatch import receiver
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from eventyay.agenda.tasks import export_schedule_html
from eventyay.base.models import CachedFile, Event
from eventyay.base.models.mail import MailTemplateRoles
from eventyay.base.signals import periodic_task
from eventyay.celery_app import app


@app.task(name='eventyay.event.periodic_event_services')
def task_periodic_event_services(event_slug):
    with scopes_disabled():
        event = (
            Event.objects.filter(slug=event_slug)
            .select_related('cfp')
            .prefetch_related('_settings_objects')
            .first()
        )
    if not event:
        return

    _now = now()
    with scope(event=event):
        last_log_entry = event.log_entries.last()
        if not event.settings.sent_mail_event_created and last_log_entry and (
            dt.timedelta(0) <= (_now - last_log_entry.timestamp) <= dt.timedelta(days=1)
        ):
            if hasattr(event, 'send_orga_notice_from_template') and event.send_orga_notice_from_template(
                MailTemplateRoles.EVENT_CREATED,
            ):
                event.settings.sent_mail_event_created = True

        if (
            not event.settings.sent_mail_cfp_closed
            and hasattr(event, 'cfp')
            and event.cfp.deadline
            and dt.timedelta(0) <= (_now - event.cfp.deadline) <= dt.timedelta(days=1)
        ):
            if hasattr(event, 'send_orga_notice_from_template') and event.send_orga_notice_from_template(
                MailTemplateRoles.CFP_CLOSED,
                stats=True,
            ):
                event.settings.sent_mail_cfp_closed = True

        if (
            not event.settings.sent_mail_event_over
            and event.date_to
            and (dt.timedelta(days=1) <= (_now - event.date_to) <= dt.timedelta(days=3))
            and event.current_schedule
            and event.current_schedule.talks.filter(is_visible=True).count()
        ):
            if hasattr(event, 'send_orga_notice_from_template') and event.send_orga_notice_from_template(
                MailTemplateRoles.EVENT_OVER,
                stats=True,
            ):
                event.settings.sent_mail_event_over = True


@app.task(name='eventyay.event.periodic_schedule_export')
def task_periodic_schedule_export(event_slug):
    from eventyay.agenda.management.commands.export_schedule_html import (
        get_export_zip_path,
    )

    with scopes_disabled():
        event = (
            Event.objects.filter(slug=event_slug).prefetch_related('_settings_objects', 'submissions__slots').first()
        )
    with scope(event=event):
        if not event.get_feature_flag('export_html_on_release'):
            return
        zip_path = get_export_zip_path(event)
        last_time = event.cache.get('last_schedule_rebuild')
        _now = now()
        if last_time and _now - last_time < dt.timedelta(hours=1):
            return
        should_rebuild_schedule = event.cache.get('rebuild_schedule_export') or not zip_path.exists()
        if should_rebuild_schedule:
            event.cache.delete('rebuild_schedule_export')
            event.cache.set('last_schedule_rebuild', _now, None)
            export_schedule_html.apply_async(kwargs={'event_id': event.id}, ignore_result=True)


@receiver(periodic_task)
def periodic_event_services(sender, **kwargs):
    with scopes_disabled():
        events = list(Event.objects.prefetch_related(
            '_settings_objects',
            'review_phases',
        ))
    for event in events:
        with scope(event=event):
            task_periodic_event_services.apply_async(args=(event.slug,), ignore_result=True)
            if event.current_schedule and event.get_feature_flag('export_html_on_release'):
                task_periodic_schedule_export.apply_async(args=(event.slug,), ignore_result=True)
            event.update_review_phase()


@receiver(signal=periodic_task)
def clean_cached_files(sender, **kwargs):
    for cf in CachedFile.objects.filter(expires__lt=now()):
        cf.delete()
