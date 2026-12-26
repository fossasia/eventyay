import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Event, Schedule
from eventyay.event import services


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('enabled', 'published', 'should_export'),
    [
        pytest.param(False, False, False, id='disabled-draft'),
        pytest.param(False, True, False, id='disabled-published'),
        pytest.param(True, False, False, id='enabled-draft'),
        pytest.param(True, True, True, id='enabled-published'),
    ],
)
def test_periodic_schedule_export_dispatch(event, mocker, enabled, published, should_export):
    with scope(event=event):
        event.feature_flags['export_html_on_release'] = enabled
        event.save(update_fields=['feature_flags'])
        if published:
            Schedule.objects.create(event=event, version='1.0', published=now())

    event_services = mocker.patch.object(services.task_periodic_event_services, 'apply_async')
    export = mocker.patch.object(services.task_periodic_schedule_export, 'apply_async')
    update_review_phase = mocker.spy(Event, 'update_review_phase')

    with CaptureQueriesContext(connection) as queries:
        services.periodic_event_services(sender=None)

    event_services.assert_called_once_with(args=(event.slug,), ignore_result=True)
    update_review_phase.assert_called_once_with(event)
    if should_export:
        export.assert_called_once_with(args=(event.slug,), ignore_result=True)
    else:
        export.assert_not_called()
    if not enabled:
        schedule_table = connection.ops.quote_name(Schedule._meta.db_table)
        assert not [query['sql'] for query in queries if schedule_table in query['sql']]
