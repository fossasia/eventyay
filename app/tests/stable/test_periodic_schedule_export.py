from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from django_scopes import scope

from eventyay.agenda.management.commands.export_schedule_html import get_export_zip_path
from eventyay.base.models import Event, Submission, TalkSlot
from eventyay.event.services import task_periodic_schedule_export


@pytest.mark.django_db
def test_pending_export_is_throttled_without_loading_talks(event, settings, tmp_path, mocker) -> None:
    settings.HTMLEXPORT_ROOT = tmp_path
    settings.CACHES = {
        'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': str(tmp_path)},
    }
    pending_key = 'schedule_export_rebuild_pending'
    with scope(event=event):
        event.feature_flags['export_html_on_release'] = True
        event.save(update_fields=['feature_flags'])
        talk = Submission.objects.create(event=event, title='Talk', submission_type=event.cfp.default_type)
        TalkSlot.objects.create(schedule=event.wip_schedule, submission=talk)
        get_export_zip_path(event).touch()
        event.settings.set(pending_key, 'pending')

    dispatch = mocker.patch('eventyay.event.services.export_schedule_html.apply_async')
    start = timezone.now()
    clock = mocker.patch('eventyay.event.services.now', return_value=start)
    with CaptureQueriesContext(connection) as queries:
        task_periodic_schedule_export(event.slug)
        dispatch.assert_called_once_with(kwargs={'event_id': event.pk}, ignore_result=True)
        clock.return_value = start + timedelta(minutes=59)
        task_periodic_schedule_export(event.slug)
        assert dispatch.call_count == 1
        clock.return_value = start + timedelta(hours=1)
        task_periodic_schedule_export(event.slug)
        assert dispatch.call_count == 2

    with scope(event=event):
        assert Event.objects.get(pk=event.pk).settings.get(pending_key) == 'pending'
    for model in (Submission, TalkSlot):
        assert not [query for query in queries if f'"{model._meta.db_table}"' in query['sql']]
