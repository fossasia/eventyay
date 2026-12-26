from unittest import mock

import pytest
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import Event


@pytest.mark.django_db
def test_schedule_toggle_updates_visibility_without_legacy_task(organizer_client, team, event):
    team.can_change_event_settings = True
    team.save()

    with scope(event=event):
        flags = dict(event.feature_flags)
        flags['show_schedule'] = False
        event.feature_flags = flags
        event.settings.talk_schedule_public = False
        event.save(update_fields=['feature_flags'])

        toggle_url = reverse(
            'orga:schedule.toggle',
            kwargs={'organizer': event.organizer.slug, 'event': event.slug},
        )
        redirect_url = str(event.orga_urls.schedule)

    with mock.patch('celery.app.task.Task.apply_async') as enqueue:
        publish_response = organizer_client.post(toggle_url)
        assert publish_response.status_code == 302
        assert publish_response.headers['Location'] == redirect_url

        with scope(event=event):
            refreshed = Event.objects.get(pk=event.pk)
            assert refreshed.get_feature_flag('show_schedule') is True
            assert refreshed.settings.talk_schedule_public is True

        unpublish_response = organizer_client.post(toggle_url)
        assert unpublish_response.status_code == 302
        assert unpublish_response.headers['Location'] == redirect_url

        with scope(event=event):
            refreshed = Event.objects.get(pk=event.pk)
            assert refreshed.get_feature_flag('show_schedule') is False
            assert refreshed.settings.talk_schedule_public is False

    assert enqueue.call_count == 0
