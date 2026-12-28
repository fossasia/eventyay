import uuid

import channels.db
import pytest
from asgiref.sync import async_to_sync
from django.utils.timezone import now
from django_scopes import scopes_disabled

from eventyay.base.models import Event, Organizer, Poll, PollOption, PollVote, Room, RoomQuestion, User
from eventyay.base.services.question import (
    MAX_QUESTION_LENGTH,
    QuestionValidationError,
    create_question,
    validate_question_content,
)
from eventyay.features.live.modules import question as question_module_mod
from eventyay.features.live.modules.poll import PollModule
from eventyay.features.live.modules.question import QuestionModule


class FakeChannelLayer:
    def __init__(self):
        self.sent = []
        self.groups = []

    async def group_send(self, group, message):
        self.sent.append((group, message))

    async def group_add(self, group, channel_name):
        self.groups.append((group, channel_name))


class FakeConsumer:
    def __init__(self, event, user, room):
        self.event = event
        self.user = user
        self.room_cache = {str(room.id): room}
        self.channel_name = f'test-channel-{uuid.uuid4()}'
        self.channel_layer = FakeChannelLayer()
        self.successes = []
        self.errors = []

    async def send_success(self, data=None):
        self.successes.append(data)

    async def send_error(self, code, message=None):
        payload = {'code': code}
        if message is not None:
            payload['message'] = message
        self.errors.append(payload)


def _create_video_room_fixture(requires_moderation=True, qa_active=True, poll_active=True):
    suffix = uuid.uuid4().hex[:8]
    with scopes_disabled():
        organizer = Organizer.objects.create(name=f'Org {suffix}', slug=f'org-{suffix}')
        event = Event.objects.create(
            organizer=organizer,
            name=f'Event {suffix}',
            slug=f'event-{suffix}',
            date_from=now(),
        )
        user = User.objects.create(
            email=f'user-{suffix}@example.com',
            fullname='Test Attendee',
        )
        room = Room.objects.create(
            event=event,
            name=f'Room {suffix}',
            module_config=[
                {
                    'type': 'question',
                    'config': {
                        'active': qa_active,
                        'requires_moderation': requires_moderation,
                    },
                },
                {
                    'type': 'poll',
                    'config': {'active': poll_active},
                },
            ],
        )
    return event, room, user


def _allow_all_permissions(monkeypatch, event):
    async def allow(*args, **kwargs):
        return True

    monkeypatch.setattr(event, 'has_permission_async', allow)


def test_validate_question_content():
    assert validate_question_content('  What time is the talk?  ') == 'What time is the talk?'

    with pytest.raises(QuestionValidationError) as exc_empty:
        validate_question_content('')
    assert exc_empty.value.code == 'question.empty'

    with pytest.raises(QuestionValidationError) as exc_spaces:
        validate_question_content('   \n\t  ')
    assert exc_spaces.value.code == 'question.empty'

    with pytest.raises(QuestionValidationError) as exc_none:
        validate_question_content(None)
    assert exc_none.value.code == 'question.empty'

    with pytest.raises(QuestionValidationError) as exc_long:
        validate_question_content('a' * (MAX_QUESTION_LENGTH + 1))
    assert exc_long.value.code == 'question.too_long'

    exact_max = 'x' * MAX_QUESTION_LENGTH
    assert validate_question_content(exact_max) == exact_max


@pytest.fixture
def keep_db_connection_open(monkeypatch):
    monkeypatch.setattr(channels.db, 'close_old_connections', lambda: None)


@pytest.mark.django_db
def test_create_question_service_rejects_blank_and_overlong(keep_db_connection_open):
    _event, room, user = _create_video_room_fixture()

    with pytest.raises(QuestionValidationError) as exc_blank:
        async_to_sync(create_question)(
            content='   ',
            sender=user,
            room=room,
            state=RoomQuestion.States.MOD_QUEUE,
        )
    assert exc_blank.value.code == 'question.empty'

    with pytest.raises(QuestionValidationError) as exc_long:
        async_to_sync(create_question)(
            content='q' * (MAX_QUESTION_LENGTH + 1),
            sender=user,
            room=room,
            state=RoomQuestion.States.MOD_QUEUE,
        )
    assert exc_long.value.code == 'question.too_long'

    with scopes_disabled():
        assert RoomQuestion.objects.filter(room=room).count() == 0


@pytest.mark.django_db
def test_question_module_rejects_empty_whitespace_and_too_long(monkeypatch, keep_db_connection_open):
    event, room, user = _create_video_room_fixture()
    _allow_all_permissions(monkeypatch, event)

    consumer = FakeConsumer(event, user, room)
    module = QuestionModule(consumer)

    for bad_content in ('', '   \t\n  ', None):
        async_to_sync(module.ask_question)({'room': str(room.id), 'content': bad_content})

    assert len(consumer.successes) == 0
    assert [err['code'] for err in consumer.errors] == [
        'question.empty',
        'question.empty',
        'question.empty',
    ]

    async_to_sync(module.ask_question)({'room': str(room.id), 'content': 'a' * (MAX_QUESTION_LENGTH + 1)})
    assert len(consumer.successes) == 0
    assert consumer.errors[-1]['code'] == 'question.too_long'

    with scopes_disabled():
        assert RoomQuestion.objects.filter(room=room).count() == 0

    # Valid question is stripped and stored cleanly.
    async_to_sync(module.ask_question)({'room': str(room.id), 'content': '  Will slides be shared?  '})
    assert len(consumer.successes) == 1
    assert consumer.successes[0]['question']['content'] == 'Will slides be shared?'
    with scopes_disabled():
        assert RoomQuestion.objects.filter(room=room).count() == 1


@pytest.mark.django_db
def test_poll_module_rejects_vote_on_closed_poll(monkeypatch, keep_db_connection_open):
    event, room, user = _create_video_room_fixture()
    _allow_all_permissions(monkeypatch, event)

    with scopes_disabled():
        poll = Poll.objects.create(
            room=room,
            content='Best language?',
            state=Poll.States.CLOSED,
        )
        option = PollOption.objects.create(poll=poll, order=1, content='Python')

    consumer = FakeConsumer(event, user, room)
    module = PollModule(consumer)

    async_to_sync(module.vote)(
        {
            'room': str(room.id),
            'id': str(poll.id),
            'options': [str(option.id)],
        }
    )

    assert len(consumer.successes) == 0
    assert len(consumer.errors) == 1
    assert consumer.errors[0]['code'] == 'poll.vote'
    assert 'not open' in consumer.errors[0]['message'].lower()


@pytest.mark.django_db
def test_poll_vote_malformed_option_preserves_existing_vote_and_hides_raw_error(monkeypatch, keep_db_connection_open):
    event, room, user = _create_video_room_fixture()
    _allow_all_permissions(monkeypatch, event)

    with scopes_disabled():
        poll = Poll.objects.create(
            room=room,
            content='Best language?',
            state=Poll.States.OPEN,
        )
        option = PollOption.objects.create(poll=poll, order=1, content='Python')
        PollVote.objects.create(option=option, sender=user)

    consumer = FakeConsumer(event, user, room)
    module = PollModule(consumer)

    async_to_sync(module.vote)(
        {
            'room': str(room.id),
            'id': str(poll.id),
            'options': ['not-a-valid-uuid'],
        }
    )

    assert len(consumer.successes) == 0
    assert len(consumer.errors) == 1
    assert consumer.errors[0]['code'] == 'poll.vote'
    assert consumer.errors[0]['message'] == 'Could not submit vote.'
    with scopes_disabled():
        assert PollVote.objects.filter(option=option, sender=user).count() == 1


@pytest.mark.django_db
def test_question_and_poll_modules_return_not_found_on_missing_id(monkeypatch, keep_db_connection_open):
    event, room, user = _create_video_room_fixture()
    _allow_all_permissions(monkeypatch, event)

    consumer = FakeConsumer(event, user, room)
    q_module = QuestionModule(consumer)
    p_module = PollModule(consumer)
    missing_id = str(uuid.uuid4())

    async_to_sync(q_module.update_question)({'room': str(room.id), 'id': missing_id, 'state': 'visible'})
    async_to_sync(q_module.delete_question)({'room': str(room.id), 'id': missing_id})
    async_to_sync(p_module.update_poll)({'room': str(room.id), 'id': missing_id, 'state': 'closed'})
    async_to_sync(p_module.delete_poll)({'room': str(room.id), 'id': missing_id})

    assert len(consumer.successes) == 0
    assert [err['code'] for err in consumer.errors] == [
        'question.not_found',
        'question.not_found',
        'poll.not_found',
        'poll.not_found',
    ]


@pytest.mark.django_db
def test_question_and_poll_modules_handle_malformed_or_missing_uuid_and_vote_errors(
    monkeypatch, keep_db_connection_open
):
    event, room, user = _create_video_room_fixture()
    _allow_all_permissions(monkeypatch, event)

    consumer = FakeConsumer(event, user, room)
    q_module = QuestionModule(consumer)
    p_module = PollModule(consumer)

    for bad_id in (None, 'not-a-uuid'):
        async_to_sync(q_module.update_question)({'room': str(room.id), 'id': bad_id, 'state': 'visible'})
        async_to_sync(q_module.delete_question)({'room': str(room.id), 'id': bad_id})
        async_to_sync(q_module.pin_question)({'room': str(room.id), 'id': bad_id})
        async_to_sync(q_module.vote)({'room': str(room.id), 'id': bad_id, 'vote': True})

        async_to_sync(p_module.update_poll)({'room': str(room.id), 'id': bad_id, 'state': 'closed'})
        async_to_sync(p_module.delete_poll)({'room': str(room.id), 'id': bad_id})
        async_to_sync(p_module.pin_poll)({'room': str(room.id), 'id': bad_id})
        async_to_sync(p_module.vote)({'room': str(room.id), 'id': bad_id, 'options': []})

    # Voting on a non-existent valid UUID poll also returns poll.not_found
    async_to_sync(p_module.vote)({'room': str(room.id), 'id': str(uuid.uuid4()), 'options': []})

    assert len(consumer.successes) == 0
    expected_codes = [
        'question.not_found',
        'question.not_found',
        'question.not_found',
        'question.not_found',
        'poll.not_found',
        'poll.not_found',
        'poll.not_found',
        'poll.not_found',
    ] * 2 + ['poll.not_found']
    assert [err['code'] for err in consumer.errors] == expected_codes


@pytest.mark.django_db
def test_question_vote_hides_raw_unexpected_exception(monkeypatch, keep_db_connection_open):
    event, room, user = _create_video_room_fixture()
    _allow_all_permissions(monkeypatch, event)

    async def boom(**kwargs):
        raise RuntimeError('sensitive database detail')

    monkeypatch.setattr(question_module_mod, 'vote_on_question', boom)

    consumer = FakeConsumer(event, user, room)
    q_module = QuestionModule(consumer)
    async_to_sync(q_module.vote)({'room': str(room.id), 'id': str(uuid.uuid4()), 'vote': True})

    assert len(consumer.successes) == 0
    assert consumer.errors == [{'code': 'question.vote', 'message': 'Could not update vote.'}]
