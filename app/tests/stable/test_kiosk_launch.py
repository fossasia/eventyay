from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from eventyay.base.models.auth import User
from eventyay.core.permissions import Permission
from eventyay.features.live.modules.auth import AuthModule, issue_kiosk_login_token
from eventyay.features.live.modules.poll import poll_module_is_active


def test_poll_module_without_active_flag_stays_on():
    assert poll_module_is_active({}) is True
    assert poll_module_is_active({'active': True}) is True
    assert poll_module_is_active({'active': False}) is False
    assert poll_module_is_active(None) is False


def test_issue_kiosk_login_token_without_secrets():
    event = MagicMock(config={})
    assert issue_kiosk_login_token(event, 'kiosk-uid') is None


def _kiosk_consumer(*, can_manage_kiosks):
    consumer = MagicMock()
    consumer.user = MagicMock()
    consumer.event = MagicMock(pk=1, config={'live_features': {'kiosks': True}})

    async def has_permission_async(*, user, permission, room=None):
        if permission == Permission.EVENT_KIOSKS_MANAGE:
            return can_manage_kiosks
        return True

    consumer.event.has_permission_async = has_permission_async
    consumer.send_success = AsyncMock()
    consumer.send_error = AsyncMock()
    return consumer


@pytest.mark.asyncio
async def test_kiosk_list_adds_launch_token_for_managers():
    consumer = _kiosk_consumer(can_manage_kiosks=True)
    users = [{'id': '9', 'token_id': 'kiosk-token', 'profile': {'display_name': 'Lobby'}}]

    def attach(event, rows):
        for row in rows:
            row['token'] = 'short-token'
        return rows

    def run_without_database(fn):
        async def wrapper(*args, **kwargs):
            return fn(*args, **kwargs)

        return wrapper

    with (
        patch(
            'eventyay.features.live.modules.auth.get_public_users',
            new=AsyncMock(return_value=users),
        ),
        patch('eventyay.features.live.modules.auth.attach_kiosk_launch_tokens', attach),
        patch(
            'eventyay.features.live.modules.auth.database_sync_to_async',
            run_without_database,
        ),
    ):
        await AuthModule(consumer).list({'type': User.UserType.KIOSK})

    sent = consumer.send_success.await_args.args[0]
    assert sent['results'][0]['token'] == 'short-token'
    consumer.send_error.assert_not_called()


@pytest.mark.asyncio
async def test_kiosk_list_hides_launch_token_without_manage_permission():
    consumer = _kiosk_consumer(can_manage_kiosks=False)
    users = [{'id': '9', 'token_id': 'kiosk-token', 'profile': {'display_name': 'Lobby'}}]

    with (
        patch(
            'eventyay.features.live.modules.auth.get_public_users',
            new=AsyncMock(return_value=users),
        ),
        patch('eventyay.features.live.modules.auth.attach_kiosk_launch_tokens') as attach,
    ):
        await AuthModule(consumer).list({'type': User.UserType.KIOSK})

    attach.assert_not_called()
    sent = consumer.send_success.await_args.args[0]
    assert 'token' not in sent['results'][0]
