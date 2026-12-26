from inspect import unwrap
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from django_scopes import scopes_disabled

from eventyay.base.models import Channel, ChatEvent, Event, Membership, Room, User
from eventyay.base.services.chat import ChatService
from eventyay.base.services.user import list_users
from eventyay.core.permissions import Permission
from eventyay.features.live.modules.auth import AuthModule


search = getattr(list_users, 'func', list_users)


@pytest.fixture(autouse=True)
def no_scopes():
    with scopes_disabled():
        yield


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
