import pytest
from django_scopes import scopes_disabled

from eventyay.base.models import Channel, ChatEvent, Membership, Room, User
from eventyay.base.services.user import list_users


search_users = list_users.func


@pytest.fixture
def make_user(event):
    def _make_user(name, **kwargs):
        return User.objects.create(event=event, token_id=f'token-{name}', profile={'display_name': name}, **kwargs)

    with scopes_disabled():
        yield _make_user


@pytest.fixture
def make_channel(event):
    def _make_channel(*members, room_name=None, volatile=False):
        room = Room.objects.create(event=event, name=room_name) if room_name else None
        channel = Channel.objects.create(event=event, room=room)
        for user in members:
            Membership.objects.create(channel=channel, user=user, volatile=volatile)
        return channel

    return _make_channel


def write_message(channel, sender, content_type='text'):
    ChatEvent.objects.create(
        id=ChatEvent.objects.count() + 1,
        channel=channel,
        event_type='channel.message',
        content={'type': content_type, 'body': 'Hello'},
        sender=sender,
    )


def search_names(event, user, search_term='', **kwargs):
    result = search_users(
        event_id=event.id,
        page=1,
        page_size=20,
        search_term=search_term,
        requesting_user_id=user.id,
        **kwargs,
    )
    return [u['profile']['display_name'] for u in result['results']]


@pytest.mark.django_db
def test_private_users_without_shared_chat_stay_hidden(event, make_user, make_channel):
    alice, bob, carol = make_user('alice'), make_user('bob'), make_user('carol')
    make_user('dora', show_publicly=True)
    make_channel(bob, carol)

    assert search_names(event, alice) == ['dora']
    assert search_names(event, alice, 'bob') == []


@pytest.mark.django_db
def test_direct_message_partner_is_found(event, make_user, make_channel):
    alice, bob = make_user('alice'), make_user('bob')
    make_channel(alice, bob)

    assert search_names(event, alice) == ['bob']
    assert search_names(event, alice, 'bo') == ['bob']
    assert search_names(event, alice, 'carol') == []


@pytest.mark.django_db
def test_direct_message_without_a_message_is_not_revealed_to_the_recipient(event, make_user, make_channel):
    alice, bob = make_user('alice'), make_user('bob')
    channel = make_channel(alice, bob)
    Membership.objects.filter(channel=channel, user=bob).update(hidden=True)

    assert search_names(event, bob) == []


@pytest.mark.django_db
def test_text_channel_members_are_found(event, make_user, make_channel):
    alice, bob = make_user('alice'), make_user('bob')
    make_channel(alice, bob, room_name='Workshop')

    assert search_names(event, alice) == ['bob']


@pytest.mark.django_db
def test_stage_chat_only_reveals_people_who_wrote_a_message(event, make_user, make_channel):
    alice, bob, carol, dora = (make_user(name) for name in ('alice', 'bob', 'carol', 'dora'))
    channel = make_channel(alice, bob, carol, dora, room_name='Stage', volatile=True)
    write_message(channel, bob)
    write_message(channel, dora, content_type='deleted')

    assert search_names(event, alice) == ['bob']

    Membership.objects.filter(channel=channel, user=bob).delete()
    assert search_names(event, alice) == ['bob']


@pytest.mark.django_db
def test_banned_chat_partner_is_left_out(event, make_user, make_channel):
    alice = make_user('alice')
    bob = make_user('bob', moderation_state=User.ModerationState.BANNED)
    make_channel(alice, bob)

    assert search_names(event, alice, include_banned=False) == []


@pytest.mark.django_db
def test_organizers_still_find_everyone(event, make_user):
    alice = make_user('alice')
    make_user('bob')

    assert search_names(event, alice, include_private=True) == ['alice', 'bob']
