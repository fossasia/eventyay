import pytest
from django.utils import timezone
from django_scopes import scope

from eventyay.agenda.tasks import export_schedule_html
from eventyay.base.models import Schedule, Submission


@pytest.mark.django_db
@pytest.mark.parametrize('make_zip, flags', [(True, ('--zip',)), (False, ())])
def test_export_schedule_html_dispatches_without_loading_submissions(event, mocker, make_zip, flags):
    with scope(event=event):
        Schedule.objects.create(event=event, version='1', published=timezone.now())
        Submission.objects.create(event=event, title='A talk', submission_type=event.cfp.default_type)

    call_command = mocker.patch('eventyay.agenda.tasks.call_command')
    load_submission = mocker.spy(Submission, 'from_db')
    export_schedule_html(event_id=event.pk, make_zip=make_zip)

    call_command.assert_called_once_with('export_schedule_html', event.slug, *flags)
    load_submission.assert_not_called()
