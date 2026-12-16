import json
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from django_scopes import scope

from eventyay.base.models import AuditLog, Channel, ChatEvent, Room, User
from eventyay.base.models.room import mask_room_config_secrets
from eventyay.base.services.chat import ChatService
from eventyay.base.services.event import _create_room
from eventyay.base.services.room import save_room, soft_delete_room
from eventyay.base.services.user import update_user
from eventyay.core.permissions import Permission
from eventyay.features.live.exceptions import ConsumerException
from eventyay.features.live.modules.auth import AuthModule
from eventyay.features.live.modules.event import EventModule


# The services are wrapped in database_sync_to_async; ``.func`` is the synchronous function.
SECRETS = ('hook-s3cret', 'jitsi-s3cret', 'zoom-s3cret')
MODULE_CONFIG = [
    {
        'type': 'chat.native',
        'config': {'webhook_url': 'https://hooks.example/in', 'webhook_hmac_secret': 'hook-s3cret'},
    },
    {'type': 'call.jitsi', 'config': {'app_id': 'app', 'app_secret': 'jitsi-s3cret', 'record': True}},
    {'type': 'call.zoom', 'config': {'client_id': 'client', 'client_secret': 'zoom-s3cret'}},
]


def assert_no_secrets(audit):
    stored = json.dumps(audit.data)
    for secret in SECRETS:
        assert secret not in stored


def test_mask_room_config_secrets_masks_copy_only():
    config = {'name': 'Room', 'module_config': MODULE_CONFIG}
    masked = mask_room_config_secrets(config)
    chat, jitsi, zoom = (module['config'] for module in masked['module_config'])
    assert chat == {'webhook_url': 'https://hooks.example/in', 'webhook_hmac_secret': '********'}
    assert jitsi == {'app_id': 'app', 'app_secret': '********', 'record': True}
    assert zoom == {'client_id': 'client', 'client_secret': '********'}
    assert config['module_config'][0]['config']['webhook_hmac_secret'] == 'hook-s3cret'


def test_mask_room_config_secrets_keeps_empty_and_non_string_values():
    config = {'module_config': [{'type': 'call.zoom', 'config': {'client_secret': '', 'password_required': True}}]}
    assert mask_room_config_secrets(config) == config


@pytest.mark.parametrize('module_config', [1, 'hook-s3cret', {'chat.native': {'webhook_hmac_secret': 'hook-s3cret'}}])
def test_mask_room_config_secrets_masks_non_list_module_config(module_config):
    assert mask_room_config_secrets({'module_config': module_config}) == {'module_config': '********'}


def test_mask_room_config_secrets_handles_missing_or_malformed_modules():
    assert mask_room_config_secrets({'name': 'Room'}) == {'name': 'Room'}
    assert mask_room_config_secrets({'module_config': None}) == {'module_config': None}
    assert mask_room_config_secrets({'module_config': ['x', {'type': 'a'}]}) == {'module_config': ['x', {'type': 'a'}]}


@pytest.mark.django_db
def test_room_created_audit_entry_has_no_secrets(event, allow_all_entitlements):
    with scope(event=event):
        room, _ = _create_room.func({'event': event, 'name': 'Room', 'module_config': MODULE_CONFIG})
        audit = AuditLog.objects.get(event=event, type='event.room.added')
        assert_no_secrets(audit)
        room.refresh_from_db()
        assert room.module_config[0]['config']['webhook_hmac_secret'] == 'hook-s3cret'


@pytest.mark.django_db
def test_room_updated_audit_entry_has_no_secrets(event):
    with scope(event=event):
        room = Room.objects.create(event=event, name='Room', module_config=MODULE_CONFIG)
        old = {'name': 'Room', 'module_config': MODULE_CONFIG}
        room.name = 'Renamed'
        new = save_room.func(event, room, ['name'], old_data=old, by_user=None)
        audit = AuditLog.objects.get(event=event, type='event.room.updated')
        assert_no_secrets(audit)
        assert audit.data['new']['name'] == {'en': 'Renamed'}
        # The caller still gets the real config back.
        assert new['module_config'][0]['config']['webhook_hmac_secret'] == 'hook-s3cret'


@pytest.mark.django_db
def test_room_deleted_audit_entry_has_no_secrets(event):
    with scope(event=event):
        room = Room.objects.create(event=event, name='Room', module_config=MODULE_CONFIG)
        soft_delete_room(event, room, by_user=None)
        assert_no_secrets(AuditLog.objects.get(event=event, type='event.room.deleted'))


@pytest.mark.asyncio
async def test_event_module_auditlog_get_requires_event_update_permission():
    consumer = MagicMock()
    consumer.user = MagicMock()
    consumer.event = MagicMock()
    consumer.event.has_permission_async = AsyncMock(return_value=False)
    consumer.send_success = AsyncMock()

    module = EventModule(consumer)
    with patch('eventyay.features.live.modules.event.get_audit_log', new=AsyncMock()) as mock_get:
        with pytest.raises(ConsumerException) as excinfo:
            await module.auditlog_get({'page': 1, 'page_size': 10, 'order': 'desc'})

    assert excinfo.value.code == 'auth.denied'
    consumer.event.has_permission_async.assert_awaited_once_with(
        user=consumer.user, permission=Permission.EVENT_UPDATE
    )
    mock_get.assert_not_awaited()
    consumer.send_success.assert_not_awaited()


def test_update_user_records_actor_separately_from_target():
    admin = MagicMock(pk=uuid.uuid4())
    target = MagicMock(
        pk=uuid.uuid4(),
        traits=['attendee'],
        profile={'display_name': 'Target'},
        pretalx_id=None,
    )
    qs = MagicMock()
    qs.select_for_update.return_value = qs
    qs.get.return_value = target

    with (
        patch('eventyay.base.services.user.User.objects.select_related', return_value=qs),
        patch('eventyay.base.services.user.AuditLog.objects.create') as mock_create,
    ):
        update_user.__wrapped__(
            'ev-1',
            target.pk,
            data={'profile': {'display_name': 'Updated'}},
            is_admin=True,
            serialize=False,
            by_user=admin,
        )
        assert mock_create.call_args.kwargs['user'] is admin
        assert mock_create.call_args.kwargs['data']['object'] == str(target.pk)

        mock_create.reset_mock()
        update_user.__wrapped__('ev-1', target.pk, traits=['attendee', 'vip'], serialize=False)
        assert mock_create.call_args.kwargs['user'] is None


@pytest.mark.asyncio
async def test_auth_module_admin_update_passes_by_user():
    admin = MagicMock(pk=uuid.uuid4())
    target = MagicMock(pk=uuid.uuid4(), type='person')
    target.serialize_public.return_value = {'id': str(target.pk)}
    consumer = MagicMock(user=admin, event=MagicMock(id='ev-1', config={}), socket_id='sock-1')
    consumer.event.has_permission_async = AsyncMock(return_value=True)
    consumer.send_success = AsyncMock()

    with (
        patch('eventyay.features.live.modules.auth.update_user', return_value=target) as mock_update,
        patch('eventyay.features.live.modules.auth.user_broadcast', new=AsyncMock()),
    ):
        await AuthModule(consumer).admin_update({'id': str(target.pk), 'profile': {'display_name': 'New'}})

    assert mock_update.call_args.kwargs['by_user'] is admin


@pytest.mark.asyncio
async def test_auth_module_kiosk_update_passes_by_user():
    admin = MagicMock(pk=uuid.uuid4())
    target = MagicMock(pk=uuid.uuid4(), type=User.UserType.KIOSK)
    target.serialize_public.return_value = {'id': str(target.pk)}
    consumer = MagicMock(
        user=admin,
        event=MagicMock(id='ev-1', pk='ev-1', config={'live_features': {'kiosks': True}}),
        socket_id='sock-1',
    )
    consumer.event.has_permission_async = AsyncMock(return_value=True)
    consumer.send_success = AsyncMock()

    with (
        patch('eventyay.features.live.modules.auth.get_user_by_id', return_value=target),
        patch('eventyay.features.live.modules.auth.update_user', return_value=target) as mock_update,
        patch('eventyay.features.live.modules.auth.user_broadcast', new=AsyncMock()),
    ):
        await AuthModule(consumer).kiosk_update({'id': str(target.pk), 'profile': {'display_name': 'Lobby Kiosk'}})

    assert mock_update.call_args.kwargs['by_user'] is admin


def test_chat_update_event_sets_by_same_user_accurately():
    sender_id = uuid.uuid4()
    sender = MagicMock(id=sender_id)
    moderator = MagicMock(id=uuid.uuid4())
    chat_event = MagicMock(pk=10, sender_id=sender_id)
    chat_event.serialize_public.return_value = {'sender': str(sender_id), 'content': {}}
    service = ChatService(MagicMock(pk='ev-1'))

    fn = ChatService.update_event
    while hasattr(fn, '__wrapped__') or hasattr(fn, 'func'):
        fn = getattr(fn, '__wrapped__', None) or getattr(fn, 'func')

    with patch('eventyay.base.services.chat.AuditLog.objects.create') as mock_create:
        fn(service, chat_event, {'body': 'edit'}, by_user=sender)
        assert mock_create.call_args.kwargs['data']['by_same_user'] is True

        fn(service, chat_event, {'body': 'mod'}, by_user=moderator)
        assert mock_create.call_args.kwargs['data']['by_same_user'] is False


@pytest.mark.django_db
def test_update_user_and_chat_audit_records_in_db(event):
    with scope(event=event):
        admin = User.objects.create(event=event, token_id='admin-tok', profile={'display_name': 'Admin'})
        target = User.objects.create(
            event=event, token_id='target-tok', profile={'display_name': 'Target'}, traits=['attendee']
        )
        update_user(
            event.id,
            target.id,
            data={'profile': {'display_name': 'Renamed'}},
            is_admin=True,
            serialize=False,
            by_user=admin,
        )
        log = AuditLog.objects.get(event=event, type='auth.user.profile.changed')
        assert log.user_id == admin.id
        assert log.data['object'] == str(target.id)

        channel = Channel.objects.create(event=event)
        chat_event = ChatEvent.objects.create(
            id=1, channel=channel, sender=target, event_type='channel.message', content={'body': 'hi'}
        )
        service = ChatService(event)
        fn = ChatService.update_event
        while hasattr(fn, '__wrapped__') or hasattr(fn, 'func'):
            fn = getattr(fn, '__wrapped__', None) or getattr(fn, 'func')
        fn(service, chat_event, {'body': 'edited'}, by_user=target)
        assert AuditLog.objects.get(event=event, type='chat.event.updated').data['by_same_user'] is True
