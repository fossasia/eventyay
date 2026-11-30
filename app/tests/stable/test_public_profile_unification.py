import importlib
import inspect
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from django.apps import apps
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scopes_disabled

from eventyay.base.models import AuditLog, Channel, ChatEvent, Event, Room, RoomView, User
from eventyay.base.services.chat import ChatService
from eventyay.base.services.loungemesh import issue_signed_grant
from eventyay.base.services.user import get_public_users, get_user, list_users, sync_platform_profile_to_video_users
from eventyay.eventyay_common.utils import encode_email
from eventyay.features.live.channels import GROUP_ROOM_VIEWERS
from eventyay.features.live.modules.auth import AuthModule
from eventyay.features.live.modules.januscall import JanusCallModule
from eventyay.features.live.modules.room import RoomModule

fetch_users = getattr(get_public_users, 'func', get_public_users)
search_users = getattr(list_users, 'func', list_users)


def _make_event(organizer, slug):
    return Event.objects.create(
        organizer=organizer,
        name=slug,
        slug=slug,
        date_from=now(),
        date_to=now() + timedelta(days=1),
    )


@pytest.mark.django_db
def test_public_profile_syncs_across_events(client, organizer):
    with scopes_disabled():
        platform_user = User.objects.create_user(
            email='attendee@example.com',
            password='password123',
            fullname='Platform Name',
        )
        ev1, ev2 = _make_event(organizer, 'ev-one'), _make_event(organizer, 'ev-two')
        uid = encode_email(platform_user.email)
        v1 = User.objects.create(event=ev1, token_id=uid, profile={'display_name': 'Old'}, show_publicly=False)

    client.force_login(platform_user)
    url = reverse('eventyay_common:account.public-profile')

    bad_resp = client.post(url, {'display_name': '   ', 'visibility': 'public'})
    assert 'display_name' in bad_resp.context['form'].errors

    resp = client.post(url, {'display_name': 'Unified Alice', 'visibility': 'public'}, follow=True)
    assert resp.status_code == 200

    with scopes_disabled():
        platform_user.refresh_from_db()
        v1.refresh_from_db()
        v2 = get_user(ev2, with_platform_user=platform_user)
        assert (platform_user.show_publicly, v1.show_publicly, v2.show_publicly) == (True, True, True)
        assert v1.profile['display_name'] == 'Unified Alice'
        assert v2.profile['display_name'] == 'Unified Alice'

        client.post(url, {'display_name': 'Unified Alice', 'visibility': 'anonymous'})
        v1.refresh_from_db()
        assert v1.show_publicly is False


@pytest.mark.django_db
def test_anonymous_mode_masked_publicly_but_visible_to_organizers(event):
    with scopes_disabled():
        anon = User.objects.create(
            event=event,
            token_id='tok-anon',
            show_publicly=False,
            profile={
                'display_name': 'Secret Name',
                'avatar': {'url': 'https://example.invalid/pic.png'},
                'contact_email': 'secret@example.invalid',
            },
        )
        pub = User.objects.create(
            event=event,
            token_id='tok-pub',
            show_publicly=True,
            profile={'display_name': 'Public Bob'},
        )

        assert anon.serialize_public()['profile'] == {'display_name': 'Anonymous attendee'}
        assert fetch_users(event.id, ids=[str(anon.id)])[0]['profile'] == {'display_name': 'Anonymous attendee'}
        assert [u['id'] for u in search_users(event.id, 1, 20, '')['results']] == [str(pub.id)]

        self_view = anon.serialize_public(include_personal_data=True)
        assert self_view['profile']['display_name'] == 'Secret Name'
        assert self_view['show_publicly'] is False

        orga_list = search_users(
            event.id, 1, 20, 'secret@example.invalid', include_admin_info=True, include_private=True
        )
        assert orga_list['results'][0]['profile']['display_name'] == 'Secret Name'
        assert orga_list['results'][0]['email'] == 'secret@example.invalid'


@pytest.mark.django_db
def test_migration_unifies_profiles_and_logs_conflicts(organizer):
    migration_mod = importlib.import_module('eventyay.base.migrations.0102_unify_public_profiles')

    with scopes_disabled():
        platform_user = User.objects.create_user(
            email='migrate@example.com',
            password='password123',
            show_publicly=False,
            profile={'fields': {'org_custom': 'keep'}},
        )
        ev1 = _make_event(organizer, 'mig-one')
        ev2 = _make_event(organizer, 'mig-two')
        ev3 = _make_event(organizer, 'mig-three')
        uid = encode_email(platform_user.email)
        User.objects.create(
            event=ev1, token_id=uid, show_publicly=False, last_login=now() - timedelta(days=2),
            profile={'display_name': 'Older Name'},
        )
        User.objects.create(
            event=ev2, token_id=uid, show_publicly=True, last_login=now(),
            profile={'display_name': 'Recent Name'},
        )
        v_null = User.objects.create(
            event=ev3, token_id=uid, show_publicly=False, last_login=None,
            profile={'display_name': 'Null Login Name', 'fields': {'badge': 'B'}},
        )

        migration_mod.forwards(apps, None)
        platform_user.refresh_from_db()
        assert platform_user.profile['display_name'] == 'Recent Name'
        assert platform_user.profile['fields'] == {'org_custom': 'keep'}
        assert platform_user.show_publicly is True
        audit = AuditLog.objects.get(user=platform_user, type='auth.user.profile.migrated')
        assert audit.data['conflicts']['display_name']['kept'] == 'Recent Name'

        sync_platform_profile_to_video_users(platform_user)
        v_null.refresh_from_db()
        assert v_null.profile['display_name'] == 'Recent Name'
        assert v_null.profile['fields'] == {'badge': 'B'}


@pytest.mark.django_db
def test_public_display_name_never_leaks_email_and_loungemesh_uses_it(event):
    with scopes_disabled():
        user = User.objects.create_user(
            email='private-email@example.com',
            password='password123',
            fullname='',
            show_publicly=True,
            profile={},
        )
        assert user.get_public_display_name() == 'Anonymous attendee'

        user.fullname = 'Full Name'
        user.profile = {'display_name': 'Public Alias'}
        user.save()
        server = SimpleNamespace(api_secret='test-secret-key-at-least-32-bytes-long', url='https://meet.example.invalid')
        room = SimpleNamespace(pk=42, module_config=[])
        grant_token = issue_signed_grant(event, room, user, server=server)
        import jwt as pyjwt
        claims = pyjwt.decode(grant_token, server.api_secret, algorithms=['HS256'], options={'verify_aud': False})
        assert claims['name'] == 'Public Alias'


def _run_coro_sync(coro):
    try:
        while True:
            coro.send(None)
    except StopIteration as exc:
        return exc.value


def _inline_db_sync_to_async(fn):
    async def _wrapper(*args, **kwargs):
        return fn(*args, **kwargs)
    return _wrapper


@pytest.mark.django_db
def test_set_publicly_visible_notifies_active_rooms_across_events(organizer):
    with scopes_disabled():
        platform_user = User.objects.create_user(
            email='cross-room@example.com',
            password='password123',
            show_publicly=True,
            profile={'display_name': 'Alice Cross'},
        )
        ev1, ev2 = _make_event(organizer, 'xr-one'), _make_event(organizer, 'xr-two')
        v1 = get_user(ev1, with_platform_user=platform_user)
        v2 = get_user(ev2, with_platform_user=platform_user)
        r1 = Room.objects.create(event=ev1, name='Room 1')
        r2 = Room.objects.create(event=ev2, name='Room 2')
        RoomView.objects.create(room=r1, user=v1)
        RoomView.objects.create(room=r2, user=v2)

    consumer = MagicMock()
    consumer.event = ev1
    consumer.user = v1
    consumer.socket_id = 'sock-1'
    consumer.channel_layer.group_send = AsyncMock()
    consumer.send_success = AsyncMock()
    module = AuthModule(consumer)
    module._event_config = lambda: {}

    set_vis = inspect.unwrap(AuthModule.set_publicly_visible)
    with patch('eventyay.features.live.modules.auth.database_sync_to_async', side_effect=_inline_db_sync_to_async):
        _run_coro_sync(set_vis(module, {'show_publicly': False}))

    sent_calls = consumer.channel_layer.group_send.await_args_list
    sent_payloads = {call.args[0]: call.args[1] for call in sent_calls}
    k1 = GROUP_ROOM_VIEWERS.format(id=r1.pk)
    k2 = GROUP_ROOM_VIEWERS.format(id=r2.pk)
    assert k1 in sent_payloads
    assert k2 in sent_payloads
    assert sent_payloads[k2]['type'] == 'room.viewer.removed'
    assert sent_payloads[k2]['user_id'] == str(v2.id)
    assert sent_payloads[k2]['_show_publicly'] is False

    # Verify RoomModule forwards the visibility-change removal to an attendee in event 2
    attendee_consumer = MagicMock()
    attendee_consumer.event = ev2
    attendee_consumer.event.has_permission_async = AsyncMock(return_value=False)
    attendee_consumer.event.has_organizer_role_async = AsyncMock(return_value=False)
    attendee_consumer.user = User(event=ev2, token_id='other-viewer')
    attendee_consumer.send_json = AsyncMock()
    room_module = RoomModule(attendee_consumer)
    room_module._room_from_viewer_event = lambda body: r2
    _run_coro_sync(room_module.push_viewer_removed(sent_payloads[k2]))
    attendee_consumer.send_json.assert_awaited_once_with(
        ['room.viewer.removed', {'user_id': str(v2.id)}]
    )


@pytest.mark.django_db
def test_chat_fetch_masks_channel_member_when_user_switches_to_anonymous(event):
    with scopes_disabled():
        member = User.objects.create(
            event=event,
            token_id='chat-mem-1',
            show_publicly=True,
            profile={'display_name': 'Public Member', 'avatar': {'url': 'https://example.invalid/a.png'}},
        )
        room = Room.objects.create(event=event, name='Chat Room')
        channel = Channel.objects.create(event=event, room=room)
        ChatEvent.objects.create(
            id=1,
            channel=channel,
            event_type='channel.member',
            sender=member,
            content={
                'membership': 'join',
                'user': member.serialize_public(),
            },
        )
        member.show_publicly = False
        member.save(update_fields=['show_publicly'])

    service = ChatService(event)
    with scopes_disabled():
        events, users = inspect.unwrap(ChatService.get_events)(service, channel, before_id=999999)
    assert len(events) == 1
    content_user = events[0]['content']['user']
    assert content_user['profile'] == {'display_name': 'Anonymous attendee'}
    assert 'avatar' not in content_user['profile']
    assert users[str(member.id)]['profile'] == {'display_name': 'Anonymous attendee'}


@pytest.mark.django_db
def test_janus_pending_and_raised_hands_mask_switched_anonymous_user(event):
    with scopes_disabled():
        user = User.objects.create(
            event=event,
            token_id='janus-anon-1',
            show_publicly=False,
            profile={'display_name': 'Was Public'},
        )
        room = Room.objects.create(event=event, name='Janus Room')

    consumer = MagicMock()
    consumer.event = event
    consumer.user = user
    module = JanusCallModule(consumer)
    module.room = room

    fake_redis = AsyncMock()
    fake_redis.hvals = AsyncMock(
        return_value=[json.dumps({'id': str(user.pk), 'display_name': 'Was Public', 'joined_at': 100}).encode()]
    )
    fake_redis.hgetall = AsyncMock(
        return_value={
            str(user.pk).encode(): json.dumps({'raised': True, 'raised_at': 100, 'display_name': 'Was Public'}).encode()
        }
    )
    fake_ctx = MagicMock()
    fake_ctx.__aenter__ = AsyncMock(return_value=fake_redis)
    fake_ctx.__aexit__ = AsyncMock(return_value=None)

    with patch('eventyay.features.live.modules.januscall.aredis', return_value=fake_ctx), patch(
        'eventyay.features.live.modules.januscall.database_sync_to_async', side_effect=_inline_db_sync_to_async
    ):
        pending = _run_coro_sync(module._pending_admissions())
        hands = _run_coro_sync(module._raised_hands(room.pk))

    assert pending[0]['display_name'] == 'Anonymous attendee'
    assert hands[0]['display_name'] == 'Anonymous attendee'


@pytest.mark.django_db
def test_task_process_image_updates_avatar_url_and_syncs_video_users(organizer):
    from django.core.files.base import ContentFile
    from eventyay.common.tasks import task_process_image

    with scopes_disabled():
        platform_user = User.objects.create_user(
            email='img-sync@example.com',
            password='password123',
            fullname='Image User',
            show_publicly=True,
        )
        platform_user.profile_picture.save('avatar.png', ContentFile(b'dummy'), save=True)
        ev = _make_event(organizer, 'img-ev')
        video_user = get_user(ev, with_platform_user=platform_user)

        def fake_process_image(*, image, generate_thumbnail=False):
            saved_name = image.storage.save('profiles/avatar.webp', ContentFile(b'webp'))
            image.name = saved_name
            image.instance.save(update_fields=[image.field.name])
            return True

        with patch('eventyay.common.tasks.process_image', side_effect=fake_process_image):
            task_process_image(model='User', pk=platform_user.pk, field='profile_picture', generate_thumbnail=True)

        platform_user.refresh_from_db()
        video_user.refresh_from_db()
        assert 'avatar.webp' in platform_user.profile['avatar']['url']
        assert video_user.profile['avatar']['url'] == platform_user.profile['avatar']['url']
