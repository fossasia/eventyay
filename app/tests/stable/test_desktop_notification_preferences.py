from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.urls import reverse

from eventyay.base.models import AccountNotificationPreferences, User
from eventyay.base.services.account_notification_preferences import (
    get_account_notification_preferences,
    import_legacy_account_notification_preferences,
    save_account_notification_preferences,
)
from eventyay.features.live.exceptions import ConsumerException
from eventyay.features.live.modules.auth import AuthModule


@pytest.mark.django_db
def test_account_notification_preferences_default_and_persist(user):
    assert get_account_notification_preferences(user) == {
        'available': True,
        'enabled': True,
        'play_sounds': False,
        'has_preferences': False,
        'updated_at': None,
    }

    saved = save_account_notification_preferences(user, enabled=False, play_sounds=True)
    assert saved['enabled'] is False
    assert saved['play_sounds'] is True
    assert saved['has_preferences'] is True
    assert AccountNotificationPreferences.objects.get(user=user).user.event_id is None


@pytest.mark.django_db
def test_preferences_are_account_wide_and_isolated_between_accounts(user, staff_user, event):
    save_account_notification_preferences(user, enabled=False, play_sounds=True)
    save_account_notification_preferences(staff_user, enabled=True, play_sounds=False)

    assert get_account_notification_preferences(user)['enabled'] is False
    assert get_account_notification_preferences(user)['play_sounds'] is True
    assert get_account_notification_preferences(staff_user)['enabled'] is True
    assert AccountNotificationPreferences.objects.filter(user__event=event).count() == 0

    event_persona = User.objects.create(event=event, type=User.UserType.PERSON)
    with pytest.raises(PermissionDenied):
        get_account_notification_preferences(event_persona)
    with pytest.raises(ValidationError):
        AccountNotificationPreferences.objects.create(user=event_persona)


@pytest.mark.django_db
def test_legacy_import_is_conditional_and_never_overwrites_server_preferences(user):
    result = import_legacy_account_notification_preferences(user, enabled=False, play_sounds=True)
    assert result['decision_confirmed'] is True
    assert result['imported'] is True
    assert result['preferences']['enabled'] is False
    assert result['preferences']['play_sounds'] is True

    result = import_legacy_account_notification_preferences(user, enabled=True, play_sounds=False)
    assert result['decision_confirmed'] is True
    assert result['imported'] is False
    assert result['preferences']['enabled'] is False
    assert result['preferences']['play_sounds'] is True


@pytest.mark.django_db
def test_public_video_serialization_never_contains_account_preferences(user, event):
    save_account_notification_preferences(user, enabled=False, play_sounds=True)
    persona = User.objects.create(event=event, token_id='event-persona')

    serialized = persona.serialize_public(include_personal_data=True, include_admin_info=True)
    assert 'desktop_notification_preferences' not in serialized
    assert 'account.notification_preferences' not in serialized
    assert 'desktop_notifications_enabled' not in serialized
    assert 'notification_sounds_enabled' not in serialized


@pytest.mark.asyncio
@pytest.mark.django_db
async def test_websocket_notification_preferences_are_bound_to_server_account(monkeypatch, user, staff_user):
    consumer = AsyncMock()
    consumer.account_user = user
    module = AuthModule(consumer)
    seen = []

    def get_preferences(account):
        seen.append(account)
        return {'available': True, 'enabled': False, 'play_sounds': True}

    monkeypatch.setattr(
        'eventyay.features.live.modules.auth.get_account_notification_preferences',
        get_preferences,
    )

    await module.get_notification_preferences({'account_id': staff_user.pk})

    assert seen == [user]
    consumer.send_success.assert_awaited_once_with(
        {'available': True, 'enabled': False, 'play_sounds': True}
    )


@pytest.mark.asyncio
@pytest.mark.django_db
async def test_platform_session_auth_binds_account_separately_from_video_persona(monkeypatch, user, event):
    from eventyay.features.live.modules import auth as auth_module

    persona = User.objects.create(event=event, token_id='event-persona')

    class RedisContext:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

        async def hgetall(self, key):
            return {}

    consumer = MagicMock()
    consumer.account_user = None
    consumer.scope = {'user': user, 'session': SimpleNamespace(session_key='session-key')}
    user.has_event_permission = MagicMock(return_value=False)
    user.has_organizer_permission = MagicMock(return_value=False)
    consumer.event = event
    consumer.event.config = {'live_features': {}}
    consumer.event.has_event_permission = MagicMock(return_value=False)
    consumer.event.has_organizer_permission = MagicMock(return_value=False)
    consumer.event.has_permission_async = AsyncMock(return_value=True)
    consumer.user = None
    consumer.channel_name = 'channel'
    consumer.send_json = AsyncMock()
    consumer.channel_layer.group_add = AsyncMock()

    monkeypatch.setattr(auth_module, 'login', lambda **kwargs: SimpleNamespace(
        user=persona,
        view=None,
        event_config={'rooms': []},
        chat_channels=[],
        chat_notification_counts={},
    ))
    monkeypatch.setattr(auth_module, 'get_account_notification_preferences', lambda account: {
        'available': True,
        'enabled': False,
        'play_sounds': True,
        'has_preferences': True,
        'updated_at': None,
    })
    monkeypatch.setattr(auth_module, 'aredis', RedisContext)
    monkeypatch.setattr(auth_module, 'register_user_connection', AsyncMock())
    monkeypatch.setattr(auth_module, 'get_announcements', AsyncMock(return_value=[]))
    monkeypatch.setattr(auth_module, 'is_announcements_enabled', lambda current_event: False)
    monkeypatch.setattr(auth_module.ChatService, 'enforce_forced_joins', AsyncMock())
    monkeypatch.setattr(
        'eventyay.eventyay_common.video.traits_sync.is_platform_event_admin',
        lambda platform_user, session_key=None: False,
    )

    await AuthModule(consumer).login({})

    assert consumer.account_user is user
    assert consumer.user is persona
    assert consumer.account_user.pk != consumer.user.pk
    bootstrap = consumer.send_json.await_args.args[0][1]
    assert bootstrap['account.notification_preferences']['enabled'] is False
    assert 'account.notification_preferences' not in bootstrap['user.config']

@pytest.mark.asyncio
async def test_ticket_and_anonymous_websocket_users_cannot_read_preferences():
    consumer = AsyncMock()
    consumer.account_user = None
    module = AuthModule(consumer)

    with pytest.raises(ConsumerException) as exc:
        await module.get_notification_preferences({'account_id': 123})
    assert exc.value.code == 'account.preferences.unavailable'


@pytest.mark.asyncio
async def test_websocket_legacy_import_ignores_client_account_id(monkeypatch, user, staff_user):
    consumer = AsyncMock()
    consumer.account_user = user
    module = AuthModule(consumer)
    seen = []

    def import_preferences(account, *, enabled, play_sounds):
        seen.append((account, enabled, play_sounds))
        return {'decision_confirmed': True, 'imported': True, 'preferences': {'enabled': enabled}}

    monkeypatch.setattr(
        'eventyay.features.live.modules.auth.import_legacy_account_notification_preferences',
        import_preferences,
    )

    await module.import_legacy_notification_preferences(
        {'account_id': staff_user.pk, 'enabled': False, 'play_sounds': True}
    )

    assert seen == [(user, False, True)]
    consumer.send_success.assert_awaited_once_with(
        {'decision_confirmed': True, 'imported': True, 'preferences': {'enabled': False}}
    )


@pytest.mark.asyncio
async def test_websocket_legacy_import_requires_boolean_values(user):
    consumer = AsyncMock()
    consumer.account_user = user
    module = AuthModule(consumer)

    with pytest.raises(ConsumerException) as exc:
        await module.import_legacy_notification_preferences({'enabled': 1, 'play_sounds': False})
    assert exc.value.code == 'account.preferences.invalid'


@pytest.mark.django_db
def test_account_notification_page_and_email_options_route_remain_functional(authenticated_client, user):
    desktop_url = reverse('eventyay_common:account.desktop-notifications')
    response = authenticated_client.get(desktop_url)
    assert response.status_code == 200
    assert b'Browser permission' in response.content
    assert b'Allow desktop notifications' in response.content

    response = authenticated_client.post(
        desktop_url,
        {'desktop_notifications_enabled': 'on', 'notification_sounds_enabled': 'on'},
    )
    assert response.status_code == 302
    assert get_account_notification_preferences(user)['enabled'] is True
    assert get_account_notification_preferences(user)['play_sounds'] is True

    email_options_url = reverse('eventyay_common:account.notifications')
    assert email_options_url.endswith('/account/notifications')
    response = authenticated_client.get(email_options_url)
    assert response.status_code == 200
    assert b'Email options' in response.content

    response = authenticated_client.post(email_options_url, {'notifications_send': 'off'})
    assert response.status_code == 302
    user.refresh_from_db()
    assert user.notifications_send is False


@pytest.mark.django_db
def test_account_navigation_keeps_profile_destination_and_separates_notification_pages(authenticated_client):
    response = authenticated_client.get(reverse('eventyay_common:account.desktop-notifications'))
    labels = [item['label'] for item in response.context['nav_items']]
    assert labels == [
        'General',
        'Notifications',
        'Email options',
        'Two-factor authentication',
        'OAuth applications',
        'History',
    ]


@pytest.mark.django_db
def test_email_options_active_state_and_old_route_are_preserved(authenticated_client):
    response = authenticated_client.get(reverse('eventyay_common:account.notifications'))
    nav_items = response.context['nav_items']
    assert next(item for item in nav_items if item['label'] == 'Email options')['active'] is True
