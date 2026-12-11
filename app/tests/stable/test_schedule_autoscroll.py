import datetime as dt
import pytest
from django.urls import resolve
from django_scopes import scope

from eventyay.agenda.views.schedule import ScheduleView
from eventyay.base.models import Room, Submission, SubmissionType, TalkSlot


@pytest.fixture
def schedule(event, user):
    with scope(event=event):
        event.talks_published = True
        event.save(update_fields=['talks_published'])
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        submission = Submission.objects.create(
            title='Keynote', event=event, submission_type=submission_type, content_locale='en'
        )
        submission.speakers.add(user)
        submission.accept()
        submission.confirm()
        room = Room.objects.create(event=event, name='Main Hall')
        slot = {
            'is_visible': True,
            'start': event.date_from + dt.timedelta(hours=10),
            'end': event.date_from + dt.timedelta(hours=11),
            'room': room,
        }
        TalkSlot.objects.update_or_create(submission=submission, schedule=event.wip_schedule, defaults=slot)
        event.release_schedule('v1')
        TalkSlot.objects.update_or_create(submission=submission, schedule=event.current_schedule, defaults=slot)
        return event.current_schedule


@pytest.mark.django_db
def test_schedule_page_autoscroll_attribute(client, event, schedule, rf, user):
    response = client.get(event.urls.schedule, follow=True, HTTP_ACCEPT='text/html')
    assert response.status_code == 200
    assert '<pretalx-schedule' in response.text
    assert 'disable-auto-scroll' not in response.text

    request = rf.get(f'/{event.slug}/sessions/', HTTP_ACCEPT='text/html')
    request.event = event
    request.user = user
    request.session = client.session
    request.LANGUAGE_CODE = 'en'
    request.resolver_match = resolve(str(event.urls.schedule))
    with scope(event=event):
        view_response = ScheduleView.as_view()(request, event=event.slug)
        view_response.render()
        assert '<pretalx-schedule' in view_response.text
        assert 'disable-auto-scroll' in view_response.text
