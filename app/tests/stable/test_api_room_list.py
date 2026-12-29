from datetime import UTC, datetime, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django_scopes import scope

from eventyay.base.models import Availability, Room, Submission, TalkSlot


@pytest.mark.django_db
@pytest.mark.parametrize('can_update', [False, True])
@pytest.mark.parametrize('room_count', [1, 10])
def test_room_list_availability_queries(event, authenticated_client, team, can_update, room_count):
    team.can_change_event_settings = can_update
    team.save(update_fields=['can_change_event_settings'])

    with scope(event=event):
        rooms = [Room.objects.create(event=event, name=f'Room {i}', position=i) for i in range(room_count)]
        submission = Submission.objects.create(
            event=event, title='Talk', submission_type=event.submission_types.first()
        )
        TalkSlot.objects.create(schedule=event.wip_schedule, room=rooms[0], submission=submission)
        start = datetime(2026, 1, 1, tzinfo=UTC)
        Availability.objects.create(event=event, room=rooms[0], start=start, end=start + timedelta(days=1))
        if room_count > 1:
            Availability.objects.create(event=event, room=rooms[1], start=start, end=start + timedelta(hours=1))

    url = f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/rooms/'
    with CaptureQueriesContext(connection) as queries:
        response = authenticated_client.get(url)

    assert response.status_code == 200
    results = response.json()['results']
    availability_reads = sum(Availability._meta.db_table in query['sql'] for query in queries)

    assert [room['id'] for room in results] == [room.pk for room in rooms]
    assert [room['has_linked_sessions'] for room in results] == [True] + [False] * (room_count - 1)
    if can_update:
        all_day = [[slot['allDay'] for slot in room['availabilities']] for room in results]
        assert all_day[0] == [True]
        if room_count > 1:
            assert all_day[1] == [False]
            assert all(slots == [] for slots in all_day[2:])
        assert availability_reads == 1
    else:
        assert all('availabilities' not in room and 'speaker_info' not in room for room in results)
        assert availability_reads == 0
