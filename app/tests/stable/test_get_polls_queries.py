import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django_scopes import scope

from eventyay.base.models import Room, User
from eventyay.base.models.poll import Poll, PollOption, PollVote
from eventyay.base.services.poll import get_polls


@pytest.mark.django_db
@pytest.mark.parametrize('poll_count', [2, 12])
def test_get_polls_uses_constant_queries_for_user_answers(event, poll_count: int) -> None:
    user = User.objects.create_user(email=f'poll-user-{poll_count}@example.com', password='pw')
    other_user = User.objects.create_user(email=f'other-{poll_count}@example.com', password='pw')
    with scope(event=event):
        room = Room.objects.create(event=event, name='Q&A Hall')
        other_room = Room.objects.create(event=event, name='Other Hall')
        other_poll = Poll.objects.create(room=other_room, content='Other room poll', state=Poll.States.OPEN)
        other_option = PollOption.objects.create(poll=other_poll, content='Other option', order=1)
        PollVote.objects.create(option=other_option, sender=user)

        expected_answers = {}
        for idx in range(poll_count):
            poll = Poll.objects.create(room=room, content=f'Poll {idx}', state=Poll.States.OPEN)
            opt_a = PollOption.objects.create(poll=poll, content='Yes', order=1)
            opt_b = PollOption.objects.create(poll=poll, content='No', order=2)
            PollVote.objects.create(option=opt_b, sender=other_user)
            if idx % 2 == 0:
                PollVote.objects.create(option=opt_a, sender=user)
                expected_answers[str(poll.pk)] = [str(opt_a.pk)]

        with CaptureQueriesContext(connection) as queries:
            result = get_polls.func(room=room.id, for_user=user)

    assert len(result) == poll_count
    for item in result:
        if item['id'] in expected_answers:
            assert item['answers'] == expected_answers[item['id']]
            assert 'results' in item
        else:
            assert 'answers' not in item
            assert 'results' not in item

    option_queries = [q['sql'] for q in queries if PollOption._meta.db_table in q['sql']]
    # 1 prefetch query for poll options + 1 query for all user answers across the room's polls.
    assert len(option_queries) == 2
    assert len(queries) == 3


@pytest.mark.django_db
def test_get_polls_empty_room_skips_answer_query(event) -> None:
    user = User.objects.create_user(email='empty-poll@example.com', password='pw')
    with scope(event=event):
        room = Room.objects.create(event=event, name='Empty Hall')
        with CaptureQueriesContext(connection) as queries:
            result = get_polls.func(room=room.id, for_user=user)

    assert result == []
    option_queries = [q['sql'] for q in queries if PollOption._meta.db_table in q['sql']]
    assert option_queries == []
    assert len(queries) == 1
