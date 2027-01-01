from concurrent.futures import ThreadPoolExecutor
from inspect import unwrap
from queue import Queue
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from channels.db import database_sync_to_async
from django.apps import apps
from django.db import connection, connections, transaction
from django_scopes import scope

from eventyay.base.models import Channel, ChatEvent, Event, Membership, Room, User
from eventyay.base.services.chat import ChatService
from eventyay.base.services.user import list_users
from eventyay.core.permissions import Permission
from eventyay.features.live.modules.auth import AuthModule


search = getattr(list_users, 'func', list_users)


@pytest.fixture
def event(event):
    with scope(event=event):
        yield event


def make_user(event, name, **kwargs):
    return User.objects.create(event=event, profile={'display_name': name, 'fields': {}}, **kwargs)


def make_room_channel(event, name, *, volatile=False, force_join=False, deleted=False, native=True):
    room = Room.objects.create(
        event=event,
        name=name,
        module_config=[{'type': 'chat.native', 'config': {'volatile': volatile}}] if native else [],
        force_join=force_join,
        deleted=deleted,
    )
    return Channel.objects.create(event=event, room=room)


def member(channel, user, **kwargs):
    return Membership.objects.create(channel=channel, user=user, **kwargs)


def message(channel, sender, pk, **kwargs):
    return ChatEvent.objects.create(
        id=pk,
        channel=channel,
        sender=sender,
        event_type='channel.message',
        content=kwargs.pop('content', {'type': 'text', 'body': 'Hello'}),
        **kwargs,
    )


def visible(event, requester):
    return {u['id'] for u in search(event.id, 1, 100, '', requesting_user=requester)['results']}


@pytest.mark.django_db
def test_contacts_include_visible_authors_without_membership_but_not_silent_members(event, monkeypatch):
    requester = make_user(event, 'Requester')
    public = make_user(event, 'Public', show_publicly=True)
    writer = make_user(event, 'Writer')
    silent = make_user(event, 'Silent')
    unrelated = make_user(event, 'Unrelated')
    unreadable = make_user(event, 'Unreadable')
    removed = make_user(event, 'Removed')
    absent = make_user(event, 'Absent chat')
    visible_channel = make_room_channel(event, 'Readable')
    denied_channel = make_room_channel(event, 'Denied')
    deleted_channel = make_room_channel(event, 'Deleted', deleted=True)
    no_chat_channel = make_room_channel(event, 'No chat', native=False)
    member(visible_channel, silent, joined_by_force=False)
    for pk, channel, author in (
        (1, visible_channel, writer),
        (2, denied_channel, unreadable),
        (3, deleted_channel, removed),
        (4, no_chat_channel, absent),
    ):
        message(channel, author, pk)
    monkeypatch.setattr(
        Event,
        'has_permission',
        lambda self, *, user, permission, room=None: (
            permission == Permission.ROOM_CHAT_READ and room.pk != denied_channel.room_id
        ),
    )
    assert visible(event, requester) == {str(public.pk), str(writer.pk)}
    member(visible_channel, requester, joined_by_force=False)
    assert visible(event, requester) == {str(public.pk), str(writer.pk), str(silent.pk)}
    assert str(unrelated.pk) not in visible(event, requester)


@pytest.mark.django_db
def test_direct_messages_only_count_while_enabled_and_other_chat_still_works(event, monkeypatch):
    requester = make_user(event, 'Requester')
    dm_only = make_user(event, 'DM only')
    both = make_user(event, 'Both')
    other = make_user(event, 'Other DM')
    direct = Channel.objects.create(event=event)
    unrelated_dm = Channel.objects.create(event=event)
    for user in (requester, dm_only, both):
        member(direct, user)
    member(unrelated_dm, other)
    chat = make_room_channel(event, 'Readable')
    message(chat, both, 1)
    message(direct, dm_only, 2)
    message(unrelated_dm, other, 3)
    monkeypatch.setattr(Event, 'has_permission', lambda self, **kwargs: True)
    event.config = {'live_features': {'direct_messaging': True}}
    event.save(update_fields=['config'])
    assert visible(event, requester) == {str(dm_only.pk), str(both.pk)}
    event.config = {'live_features': {'direct_messaging': False}}
    event.save(update_fields=['config'])
    assert visible(event, requester) == {str(both.pk)}


@pytest.mark.django_db
def test_forced_join_provenance_survives_disabling_force_join(event, monkeypatch):
    requester = make_user(event, 'Requester')
    forced = make_user(event, 'Forced')
    explicit = make_user(event, 'Explicit persistent join')
    old_unknown = make_user(event, 'Legacy unknown')
    volatile = make_user(event, 'Volatile viewer')
    channel = make_room_channel(event, 'Volatile', volatile=True, force_join=True)
    monkeypatch.setattr(Event, 'has_permission', lambda self, **kwargs: True)
    service = ChatService(event)
    add = unwrap(ChatService.add_channel_user)
    # ASGI decorator exposes the underlying sync method as an unbound function.
    add(service, channel.pk, requester, volatile=False)
    add(service, channel.pk, forced, volatile=False, forced=True)
    add(service, channel.pk, explicit, volatile=False)
    member(channel, old_unknown)
    add(service, channel.pk, volatile, volatile=True)
    assert Membership.objects.get(channel=channel, user=forced).joined_by_force is True
    assert visible(event, requester) == {str(explicit.pk)}
    channel.room.force_join = False
    channel.room.save(update_fields=['force_join'])
    assert visible(event, requester) == {str(explicit.pk)}
    message(channel, forced, 1)
    assert visible(event, requester) == {str(explicit.pk), str(forced.pk)}
    # A deliberate persistent join is a new choice, even for an existing membership.
    add(service, channel.pk, old_unknown, volatile=False)
    assert Membership.objects.get(channel=channel, user=old_unknown).joined_by_force is False
    assert str(old_unknown.pk) in visible(event, requester)


def wait_until_blocked(pid):
    deadline = monotonic() + 10
    while monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute('SELECT cardinality(pg_blocking_pids(%s))', [pid])
            if cursor.fetchone()[0]:
                return
        sleep(0.02)
    pytest.fail('The second join did not wait for the first one.')


@pytest.mark.django_db(transaction=True, available_apps=[app.name for app in apps.get_app_configs()])
@pytest.mark.skipif(connection.vendor != 'postgresql', reason='Requires PostgreSQL row locks.')
@pytest.mark.parametrize('forced_first', [True, False], ids=['forced-first', 'explicit-first'])
def test_explicit_join_wins_over_concurrent_forced_join(event, mocker, forced_first):
    mocker.patch('eventyay.base.models.cache.VersionedModel._set_cache_version_sync')
    user = make_user(event, 'Joins twice')
    channel = make_room_channel(event, 'Volatile', volatile=True, force_join=True)
    member(channel, user, volatile=True)
    service = ChatService(event)
    add = unwrap(ChatService.add_channel_user)
    pids = Queue()

    def second_join():
        try:
            with connection.cursor() as cursor:
                cursor.execute('SELECT pg_backend_pid()')
                pids.put(cursor.fetchone()[0])
            with scope(event=event):
                add(service, channel.pk, User.objects.get(pk=user.pk), volatile=False, forced=not forced_first)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with transaction.atomic():
            add(service, channel.pk, user, volatile=False, forced=forced_first)
            second = executor.submit(second_join)
            wait_until_blocked(pids.get(timeout=10))
        second.result(timeout=10)

    membership = Membership.objects.get(channel=channel, user=user)
    assert membership.volatile is False
    assert membership.joined_by_force is False


@pytest.mark.django_db
def test_room_with_null_chat_config_does_not_break_search(event, monkeypatch):
    requester = make_user(event, 'Requester')
    writer = make_user(event, 'Writer')
    channel = make_room_channel(event, 'Imported')
    channel.room.module_config = [{'type': 'chat.native', 'config': None}]
    channel.room.save(update_fields=['module_config'])
    message(channel, writer, 1)
    monkeypatch.setattr(Event, 'has_permission', lambda self, **kwargs: True)
    assert visible(event, requester) == {str(writer.pk)}


@pytest.mark.django_db
def test_edit_copy_and_deleted_original_do_not_reveal_sender(event, monkeypatch):
    requester = make_user(event, 'Requester')
    author = make_user(event, 'Author')
    chat = make_room_channel(event, 'Readable')
    monkeypatch.setattr(Event, 'has_permission', lambda self, **kwargs: True)
    original = message(chat, author, 1)
    message(chat, author, 2, replaces=original)
    assert visible(event, requester) == {str(author.pk)}
    original.content = {'type': 'deleted'}
    original.save(update_fields=['content'])
    assert not visible(event, requester)


@pytest.mark.asyncio
async def test_short_user_search_returns_minimum_without_running_query():
    consumer = SimpleNamespace(
        user=SimpleNamespace(id=1),
        event=SimpleNamespace(id=1, config={'user_list': {'search_min_chars': 3}}),
        send_success=AsyncMock(),
    )
    module = AuthModule(consumer)
    with patch('eventyay.features.live.modules.auth.list_users', new=AsyncMock()) as fetch:
        await module.user_list({'search_term': 'a', 'page': 1})
    fetch.assert_not_called()
    consumer.send_success.assert_awaited_once_with({'results': [], 'isLastPage': True, 'minimumSearchChars': 3})


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True, available_apps=[app.name for app in apps.get_app_configs()])
async def test_disabling_dm_with_refreshed_consumer_event_hides_dm_contact_for_same_user(event, monkeypatch, mocker):
    mocker.patch('eventyay.base.models.cache.VersionedModel._set_cache_version_sync')

    def setup_data():
        with scope(event=event):
            event.config = {'live_features': {'direct_messaging': True}}
            event.save(update_fields=['config'])
            requester = make_user(event, 'Requester')
            dm_only = make_user(event, 'DM only')
            room_contact = make_user(event, 'Room contact')
            direct = Channel.objects.create(event=event)
            for participant in (requester, dm_only):
                member(direct, participant)
            chat = make_room_channel(event, 'Readable')
            message(chat, room_contact, 1)

            same_user = User.objects.get(pk=requester.pk)
            assert same_user.event.config['live_features']['direct_messaging'] is True
            return same_user, Event.objects.get(pk=event.pk), dm_only, room_contact

    def disable_dm():
        Event.objects.filter(pk=event.pk).update(config={'live_features': {'direct_messaging': False}})
        return Event.objects.get(pk=event.pk)

    monkeypatch.setattr(
        Event,
        'has_permission',
        lambda self, *, user, permission, room=None: permission == Permission.ROOM_CHAT_READ,
    )
    monkeypatch.setattr(Event, 'has_permission_async', AsyncMock(return_value=False))
    monkeypatch.setattr(Event, 'has_organizer_role_async', AsyncMock(return_value=False))

    try:
        same_user, initial_event, dm_only, room_contact = await database_sync_to_async(setup_data)()
        consumer = SimpleNamespace(
            user=same_user,
            event=initial_event,
            send_success=AsyncMock(),
        )
        module = AuthModule(consumer)

        await module.user_list({'search_term': '', 'page': 1})
        first_ids = {u['id'] for u in consumer.send_success.call_args.args[0]['results']}
        assert first_ids == {str(dm_only.pk), str(room_contact.pk)}

        consumer.event = await database_sync_to_async(disable_dm)()
        assert consumer.user.event.config['live_features']['direct_messaging'] is True

        consumer.send_success.reset_mock()
        await module.user_list({'search_term': '', 'page': 1})
        second_ids = {u['id'] for u in consumer.send_success.call_args.args[0]['results']}
        assert second_ids == {str(room_contact.pk)}
    finally:
        await database_sync_to_async(connections.close_all)()

