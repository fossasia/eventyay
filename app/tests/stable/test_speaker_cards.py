from datetime import UTC, datetime, timedelta

import pytest
from django.utils import timezone
from django_scopes import scope

from eventyay.agenda.views.utils import build_speaker_cards
from eventyay.base.models import Submission, TalkSlot, Track


@pytest.mark.django_db
@pytest.mark.parametrize('session_count', (1, 10))
@pytest.mark.parametrize(
    ('end_minutes', 'expected_end'), [(None, '2030-05-01T15:15:00+05:30'), (20, '2030-05-01T14:50:00+05:30')]
)
def test_speaker_cards_load_local_session_times_in_bulk(
    event, room, user, staff_user, django_assert_num_queries, session_count, end_minutes, expected_end
) -> None:
    with scope(event=event):
        event.timezone = 'Asia/Kolkata'
        event.save(update_fields=['timezone'])
        event.schedules.create(version='v1', published=timezone.now())
        profiles = [user.event_profile(event), staff_user.event_profile(event)]
        session_type = event.cfp.default_type
        session_type.default_duration = 45
        session_type.save(update_fields=['default_duration'])
        track = Track.objects.create(event=event, name='Community', color='#123456')
        for index in range(session_count):
            submission = Submission.objects.create(
                event=event, title=f'Talk {index}', submission_type=session_type, track=track, content_locale='en'
            )
            submission.speakers.add(user)
            if index == 0:
                submission.speakers.add(staff_user)
            start = datetime(2030, 5, 1, 9, tzinfo=UTC) + timedelta(hours=index)
            TalkSlot.objects.create(
                submission=submission,
                schedule=event.current_schedule,
                room=room,
                is_visible=True,
                start=start,
                end=start + timedelta(minutes=end_minutes) if end_minutes is not None else None,
            )

        # One query for the slots and their session data, one for all speakers.
        with django_assert_num_queries(2):
            speaker, co_speaker = build_speaker_cards(profiles, event)

    sessions = speaker['sessions']
    assert [session['title'] for session in sessions] == [f'Talk {index}' for index in range(session_count)]
    assert co_speaker['sessions'] == [sessions[0]]
    assert sessions[0]['start'] == '2030-05-01T14:30:00+05:30'
    assert sessions[0]['end'] == expected_end
    assert sessions[0]['room'] == {'id': str(room.pk), 'name': room.name}
    assert sessions[0]['track'] == {'id': str(track.pk), 'name': track.name, 'color': track.color}
    assert sessions[0]['content_locale'] == 'en'
