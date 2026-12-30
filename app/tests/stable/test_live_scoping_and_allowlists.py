import uuid
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from asgiref.sync import async_to_sync
from channels import db as channels_db
from django_scopes import scope
from openpyxl import load_workbook

from eventyay.base.models import Channel, ChatEvent, Event, Poll, PollOption, QuestionVote, Room, RoomQuestion, User
from eventyay.base.models.auth import EventGrant, RoomGrant
from eventyay.base.models.storage_model import StoredFile
from eventyay.base.services.chat import ChatService
from eventyay.base.services.question import update_question
from eventyay.features.analytics.graphs.tasks import (
    generate_chat_history,
    generate_poll_history,
    generate_question_history,
)
from eventyay.features.live.modules.poll import PollModule
from eventyay.features.live.modules.question import QuestionModule


pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures('allow_all_entitlements')]


@pytest.fixture(autouse=True)
def scoped_event(event, monkeypatch):
    # Keep the pytest transaction's connection open across the Channels wrapper.
    monkeypatch.setattr(channels_db, 'close_old_connections', lambda: None)
    with scope(event=event):
        yield


@pytest.fixture
def other_event(event):
    return Event.objects.create(
        organizer=event.organizer, name='Other Event', slug='otherevent', date_from=event.date_from
    )


def make_room(event, name='Live Room'):
    with scope(event=event):
        return Room.objects.create(
            event=event,
            name=name,
            module_config=[
                {'type': 'question', 'config': {'active': True}},
                {'type': 'poll', 'config': {'active': True}},
            ],
        )


@pytest.fixture
def live_room(event):
    return make_room(event)


@pytest.fixture
def other_room(event):
    return make_room(event, 'Other Room')


@pytest.fixture
def moderator(event):
    return User.objects.create(event=event, traits=['admin'])


@pytest.fixture
def attendee(event):
    return User.objects.create(event=event)


@pytest.fixture
def question(live_room, attendee):
    return RoomQuestion.objects.create(room=live_room, sender=attendee, content='Why?')


@pytest.fixture
def poll(live_room):
    poll = Poll.objects.create(room=live_room, content='Lunch')
    PollOption.objects.create(poll=poll, content='Pizza', order=1)
    return poll


@pytest.fixture
def consumer(event, moderator):
    return SimpleNamespace(
        event=event,
        user=moderator,
        room_cache={},
        channel_cache={},
        send_success=AsyncMock(),
        send_error=AsyncMock(),
        channel_layer=AsyncMock(),
    )


def send(module_class, consumer, command, room, **body):
    consumer.send_success.reset_mock()
    consumer.send_error.reset_mock()
    module = module_class(consumer)
    async_to_sync(module.dispatch_command)([command, 1, {'room': str(room.pk), **body}])
    return consumer.send_success.await_args.args[0] if consumer.send_success.await_count else None


def test_get_role_grants_does_not_mutate_cached_event_set(event, live_room, other_room, attendee):
    EventGrant.objects.create(event=event, user=attendee, role='viewer')
    RoomGrant.objects.create(event=event, room=live_room, user=attendee, role='admin')

    assert attendee.get_role_grants(live_room) == {'viewer', 'admin'}
    assert attendee.get_role_grants() == {'viewer'}
    assert attendee.get_role_grants(other_room) == {'viewer'}

    get_grants_async = async_to_sync(attendee.get_role_grants_async)
    assert get_grants_async(live_room) == {'viewer', 'admin'}
    assert get_grants_async() == {'viewer'}


def test_filter_mentions_only_includes_users_of_the_event(event, other_event, live_room, attendee):
    channel = Channel.objects.create(event=event, room=live_room)
    outsider = User.objects.create(event=other_event, traits=['admin'])
    account = User.objects.create(email='account@example.com', is_staff=True)

    mentioned = async_to_sync(ChatService(event).filter_mentions)(
        channel, [str(u.pk) for u in (attendee, outsider, account)], include_all_permitted=True
    )

    assert mentioned == {str(attendee.pk)}


@pytest.mark.parametrize(
    ('task', 'key', 'model'),
    [
        (generate_chat_history, 'channel', Channel),
        (generate_question_history, 'room', Room),
        (generate_poll_history, 'room', Room),
    ],
    ids=['chat', 'question', 'poll'],
)
def test_history_export_is_scoped_to_event(event, other_event, settings, tmp_path, task, key, model):
    settings.MEDIA_ROOT = str(tmp_path)

    def export_input(owner, content):
        with scope(event=owner):
            room = make_room(owner)
            channel = Channel.objects.create(event=owner, room=room)
            sender = User.objects.create(event=owner)
            ChatEvent.objects.create(
                id=room.pk,
                channel=channel,
                sender=sender,
                event_type='channel.message',
                content={'type': 'text', 'body': content},
            )
            RoomQuestion.objects.create(room=room, content=content)
            Poll.objects.create(room=room, content=content)
        return {key: str(channel.pk if key == 'channel' else room.pk)}

    with pytest.raises(model.DoesNotExist):
        task(event=str(event.pk), input=export_input(other_event, 'Foreign'))
    assert not StoredFile.objects.exists()

    url = task(event=str(event.pk), input=export_input(event, 'Own'))
    stored = StoredFile.objects.get(event=event)
    assert url == stored.file.url
    with stored.file.open('rb') as f:
        rows = load_workbook(f).worksheets[0].iter_rows(values_only=True)
        assert any('Own' in row for row in rows)


def test_vote_on_question_in_same_room(consumer, live_room, question):
    result = send(QuestionModule, consumer, 'question.vote', live_room, id=str(question.pk), vote=True)
    assert result['question']['score'] == 1
    assert QuestionVote.objects.filter(question=question, sender=consumer.user).exists()

    result = send(QuestionModule, consumer, 'question.vote', live_room, id=str(question.pk), vote=False)
    assert result['question']['score'] == 0
    assert not QuestionVote.objects.exists()


@pytest.mark.parametrize('vote', [True, False])
def test_vote_on_question_from_other_room_is_rejected(consumer, other_room, question, vote):
    if not vote:
        QuestionVote.objects.create(question=question, sender=consumer.user)

    send(QuestionModule, consumer, 'question.vote', other_room, id=str(question.pk), vote=vote)

    assert consumer.send_error.await_args.args == ('question.vote',)
    assert QuestionVote.objects.filter(question=question).count() == (0 if vote else 1)


def test_update_question_records_state_and_moderator(consumer, live_room, question):
    send(QuestionModule, consumer, 'question.update', live_room, id=str(question.pk), state='visible')
    question.refresh_from_db()
    assert question.state == RoomQuestion.States.VISIBLE
    assert question.moderator == consumer.user

    async_to_sync(update_question)(id=question.pk, room=live_room, state='archived')
    question.refresh_from_db()
    assert question.state == RoomQuestion.States.ARCHIVED
    assert question.moderator == consumer.user


def test_update_question_sets_and_clears_answered(consumer, live_room, question):
    for answered in (True, False):
        result = send(QuestionModule, consumer, 'question.update', live_room, id=str(question.pk), answered=answered)
        question.refresh_from_db()
        assert result['question']['answered'] is answered
        assert question.answered is answered


def test_update_question_ignores_internal_fields(consumer, live_room, other_room, question, attendee, moderator):
    original_pk, original_timestamp = question.pk, question.timestamp

    send(
        QuestionModule,
        consumer,
        'question.update',
        live_room,
        id=str(original_pk),
        content='How?',
        state='visible',
        is_pinned=True,
        pk=str(uuid.uuid4()),
        room_id=other_room.pk,
        sender_id=moderator.pk,
        timestamp=(original_timestamp - timedelta(days=1)).isoformat(),
    )

    question = RoomQuestion.objects.get()
    assert (question.content, question.state, question.is_pinned) == ('How?', 'visible', True)
    assert question.pk == original_pk
    assert question.room == live_room
    assert question.sender == attendee
    assert question.timestamp == original_timestamp


def test_update_poll_ignores_internal_fields(consumer, live_room, other_room, poll):
    original_pk, original_timestamp = poll.pk, poll.timestamp

    send(
        PollModule,
        consumer,
        'poll.update',
        live_room,
        id=str(original_pk),
        content='Dinner',
        poll_type='multi',
        state='closed',
        is_pinned=True,
        pk=str(uuid.uuid4()),
        room_id=other_room.pk,
        timestamp=(original_timestamp - timedelta(days=1)).isoformat(),
        cached_results={'forged': 99},
    )

    poll = Poll.objects.get()
    assert (poll.content, poll.poll_type, poll.state, poll.is_pinned) == ('Dinner', 'multi', 'closed', True)
    assert poll.pk == original_pk
    assert poll.room == live_room
    assert poll.timestamp == original_timestamp
    assert poll.cached_results == {str(poll.options.get().pk): 0}


def test_poll_options_ignore_internal_fields(consumer, live_room, other_room, poll):
    option = poll.options.get()
    foreign_poll = Poll.objects.create(room=other_room, content='Foreign')
    foreign_option = PollOption.objects.create(poll=foreign_poll, content='Untouched')
    forged = {'pk': str(foreign_option.pk), 'poll_id': str(foreign_poll.pk)}

    send(
        PollModule,
        consumer,
        'poll.update',
        live_room,
        id=str(poll.pk),
        options=[{'id': str(option.pk), 'content': 'Pasta', 'order': 2, **forged}, {'content': 'Soup', **forged}],
    )
    created = send(
        PollModule, consumer, 'poll.create', live_room, content='New', options=[{'content': 'Tea', **forged}]
    )

    assert list(poll.options.values_list('content', 'order')) == [('Soup', 1), ('Pasta', 2)]
    assert poll.options.filter(pk=option.pk).exists()
    assert list(PollOption.objects.filter(poll_id=created['poll']['id']).values_list('content', flat=True)) == ['Tea']
    assert list(foreign_poll.options.values_list('pk', 'content')) == [(foreign_option.pk, 'Untouched')]
