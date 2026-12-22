from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from eventyay.base.models import Event
from eventyay.base.models.auth import ShortToken, User
from eventyay.core.permissions import Permission
from eventyay.features.live.modules.auth import (
    AuthModule,
    attach_kiosk_launch_tokens,
    issue_kiosk_login_token,
)
from eventyay.features.live.modules.poll import poll_module_is_active

JWT_SECRET = 'kiosk-secret-for-tests-32bytes!!'
JWT_CONFIG = {
    'JWT_secrets': [
        {
            'secret': JWT_SECRET,
            'issuer': 'eventyay',
            'audience': 'eventyay',
        }
    ]
}


def configure_jwt(event):
    event.config = JWT_CONFIG
    event.save(update_fields=['config'])
    return event


def decode_short_token(event, short_token):
    row = ShortToken.objects.get(event=event, short_token=short_token)
    return jwt.decode(
        row.long_token,
        JWT_SECRET,
        algorithms=['HS256'],
        audience='eventyay',
        issuer='eventyay',
    )


def create_unrelated_tokens(event, count):
    expires = timezone.now() + timedelta(days=30)
    ShortToken.objects.bulk_create(
        [
            ShortToken(
                event=event,
                long_token=f'unrelated-token-{index}',
                expires=expires,
            )
            for index in range(count)
        ]
    )


def test_poll_module_without_active_flag_stays_on():
    assert poll_module_is_active({}) is True
    assert poll_module_is_active({'active': True}) is True
    assert poll_module_is_active({'active': False}) is False
    assert poll_module_is_active(None) is False


def test_issue_kiosk_login_token_without_secrets():
    event = MagicMock(config={})
    assert issue_kiosk_login_token(event, 'kiosk-uid') is None


@pytest.mark.django_db
def test_issue_kiosk_login_token_signs_and_reuses(event):
    configure_jwt(event)

    first = issue_kiosk_login_token(event, 'kiosk-uid')
    second = issue_kiosk_login_token(event, 'kiosk-uid')
    assert first
    assert first == second

    row = ShortToken.objects.get(event=event, short_token=first)
    payload = decode_short_token(event, first)
    assert row.kiosk_token_id == 'kiosk-uid'
    assert payload['uid'] == 'kiosk-uid'
    assert payload['traits'] == ['-kiosk']
    assert payload['iss'] == 'eventyay'
    assert payload['aud'] == 'eventyay'
    assert ShortToken.objects.filter(event=event).count() == 1

    other = issue_kiosk_login_token(event, 'other-uid')
    assert other != first
    assert ShortToken.objects.filter(event=event).count() == 2


@pytest.mark.django_db
def test_kiosk_list_tokens_stay_bound_to_event_and_kiosk(event, organizer):
    configure_jwt(event)
    other_event = Event.objects.create(
        organizer=organizer,
        name='Other Event',
        slug='otherevent',
        date_from=event.date_from,
        date_to=event.date_to,
        currency='USD',
        locale='en',
        live=True,
    )
    configure_jwt(other_event)

    token = issue_kiosk_login_token(event, 'kiosk-uid')
    other_event_token = issue_kiosk_login_token(other_event, 'kiosk-uid')
    assert token != other_event_token

    row = ShortToken.objects.get(event=event, short_token=token)
    row.kiosk_token_id = 'other-uid'
    row.save(update_fields=['kiosk_token_id'])

    reused = issue_kiosk_login_token(event, 'other-uid')
    assert reused != token
    payload = decode_short_token(event, reused)
    assert payload['uid'] == 'other-uid'
    assert payload['traits'] == ['-kiosk']


@pytest.mark.django_db
def test_attach_kiosk_launch_tokens_stays_bounded_with_many_tokens(event):
    configure_jwt(event)
    create_unrelated_tokens(event, 40)
    users = [
        {'id': '1', 'token_id': 'kiosk-a'},
        {'id': '2', 'token_id': 'kiosk-b'},
        {'id': '3', 'token_id': 'kiosk-c'},
    ]

    first = attach_kiosk_launch_tokens(event, [dict(user) for user in users])
    tokens = [user['token'] for user in first]
    assert all(tokens)
    assert len(set(tokens)) == 3
    assert ShortToken.objects.filter(event=event, kiosk_token_id__isnull=False).count() == 3

    decode_calls = {'count': 0}
    real_decode = jwt.decode

    def counting_decode(*args, **kwargs):
        decode_calls['count'] += 1
        return real_decode(*args, **kwargs)

    with (
        patch('eventyay.features.live.modules.auth.jwt.decode', counting_decode),
        CaptureQueriesContext(connection) as first_queries,
    ):
        second = attach_kiosk_launch_tokens(event, [dict(user) for user in users])

    assert [user['token'] for user in second] == tokens
    assert decode_calls['count'] == 3
    assert ShortToken.objects.filter(event=event, kiosk_token_id__isnull=False).count() == 3

    create_unrelated_tokens(event, 40)
    with CaptureQueriesContext(connection) as later_queries:
        attach_kiosk_launch_tokens(event, [dict(user) for user in users])

    assert len(later_queries) == len(first_queries)
    assert len(first_queries) <= 2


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
