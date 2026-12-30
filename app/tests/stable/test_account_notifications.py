import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from bs4 import BeautifulSoup
from django.contrib.auth.models import AnonymousUser
from django.urls import resolve, reverse
from django_scopes import scope, scopes_disabled

from eventyay.base.models.auth import User
from eventyay.base.services.user import schedule_account_desktop_notification_refresh
from eventyay.eventyay_common.navigation import get_account_navigation
from eventyay.eventyay_common.utils import encode_email
from eventyay.features.live.channels import GROUP_USER
from eventyay.multidomain.views import VideoSPAView

REPO_APP = Path(__file__).resolve().parents[2] / 'eventyay'


def test_desktop_notifications_require_login(rf):
    url = reverse('eventyay_common:account.notifications')
    request = rf.get(url)
    request.user = AnonymousUser()
    response = resolve(url).func(request)

    assert url == '/common/account/notifications'
    assert response.status_code == 302
    location = urlsplit(response.url)
    assert location.path == reverse('auth.login')
    assert parse_qs(location.query)['next'] == [url]


def test_email_options_use_the_email_options_url():
    assert reverse('eventyay_common:account.email-options') == '/common/account/email-options'


@pytest.mark.parametrize('page', ['account.notifications', 'account.email-options'])
def test_notification_pages_have_separate_sidebar_items(rf, page):
    request = rf.get(reverse(f'eventyay_common:{page}'))
    request.resolver_match = resolve(request.path)
    nav = get_account_navigation(request)

    assert [str(item['label']) for item in nav] == [
        'General',
        'Notifications',
        'Email options',
        'Two-factor authentication',
        'OAuth applications',
        'History',
    ]
    assert [item['url'] for item in nav if item['active']] == [reverse(f'eventyay_common:{page}')]


@pytest.mark.django_db
def test_desktop_notification_page_has_browser_controls(authenticated_client):
    response = authenticated_client.get(reverse('eventyay_common:account.notifications'))
    doc = BeautifulSoup(response.content, 'lxml')

    assert doc.h1.get_text(strip=True) == 'Notifications'
    assert doc.select_one('#notifications-notify[type=checkbox][name=notify]')
    assert doc.select_one('#notifications-sounds[type=checkbox][name=playSounds]')
    assert doc.select_one('#notifications-permission[type=button]')
    assert doc.select_one('script[type=module][src$="desktop-notifications.js"]')
    assert doc.select_one('#desktop-notifications-form[method=post]')
    assert not doc.select_one('[name=notifications_send]')


@pytest.mark.django_db
def test_email_options_keep_the_existing_notification_settings(authenticated_client):
    response = authenticated_client.get(reverse('eventyay_common:account.email-options'))
    doc = BeautifulSoup(response.content, 'lxml')

    assert doc.h1.get_text(strip=True) == 'Email options'
    assert doc.select_one('[name=notifications_send]')
    assert not doc.select_one('#desktop-notifications-form')
    page_text = doc.get_text(' ', strip=True)
    assert 'Email notifications are turned on according to the settings below.' in page_text
    assert 'Notifications are turned on according to the settings below.' not in page_text
    assert 'Choose emails to get' in page_text


@pytest.mark.django_db
@pytest.mark.parametrize('enabled', [False, True])
def test_email_toggle_still_saves_and_logs(authenticated_client, user, enabled):
    user.notifications_send = not enabled
    user.save(update_fields=['notifications_send'])
    url = reverse('eventyay_common:account.email-options')

    response = authenticated_client.post(url, {'notifications_send': 'on' if enabled else 'off'})

    assert response.status_code == 302
    assert response.url == url
    user.refresh_from_db()
    assert user.notifications_send is enabled
    action = user.all_logentries.order_by('-datetime', '-id').values_list('action_type', flat=True).first()
    assert action == f'eventyay.user.settings.notifications.{"enabled" if enabled else "disabled"}'


@pytest.mark.django_db
def test_desktop_notification_settings_save_on_the_account(authenticated_client, user):
    url = reverse('eventyay_common:account.notifications')

    response = authenticated_client.post(url, {'notify': 'on', 'playSounds': 'on'})

    assert response.status_code == 302
    assert response.url == url
    user.refresh_from_db()
    assert user.desktop_notifications_enabled is True
    assert user.desktop_notification_sounds is True
    assert user.desktop_notification_settings() == {'notify': True, 'playSounds': True}

    response = authenticated_client.post(url, {})
    user.refresh_from_db()
    assert user.desktop_notifications_enabled is False
    assert user.desktop_notification_sounds is False


@pytest.mark.django_db
def test_desktop_notification_save_notifies_connected_video_personas(
    authenticated_client, user, event, django_capture_on_commit_callbacks
):
    token = encode_email(user.email)
    with scopes_disabled():
        persona = User.objects.create(
            event=event,
            token_id=token,
            profile={'display_name': 'Test User', 'contact_email': user.email},
        )
    sent = []

    class RecordingLayer:
        async def group_send(self, group, message):
            sent.append((group, message))

    with patch(
        'eventyay.base.services.user.get_channel_layer',
        return_value=RecordingLayer(),
    ):
        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            response = authenticated_client.post(
                reverse('eventyay_common:account.notifications'),
                {'playSounds': 'on'},
            )
        for callback in callbacks:
            if getattr(callback, 'persona_profile_refresh', False):
                callback()

    assert response.status_code == 302
    persona_messages = [
        message
        for group, message in sent
        if group == GROUP_USER.format(id=persona.pk)
    ]
    assert persona_messages
    assert persona_messages[0]['event_type'] == 'user.updated'
    assert persona_messages[0]['data']['desktop_notification_settings'] == {
        'notify': False,
        'playSounds': True,
    }
    assert persona_messages[0]['data']['desktop_notification_scope'] == user.desktop_notification_scope()
    assert 'desktop_notification_settings' not in persona.serialize_public()
    assert 'desktop_notification_scope' not in persona.serialize_public()


def video_config(rf, event, user):
    request = rf.get(f'/{event.organizer.slug}/{event.slug}/video/')
    request.user = user
    request.session = SimpleNamespace(session_key=None)
    with scope(event=event):
        response = VideoSPAView.as_view()(request, organizer=event.organizer.slug, event=event.slug)
    assert response.status_code == 200
    payload = response.content.decode('utf-8').split('<script>window.eventyay=', 1)[1].split('</script>', 1)[0]
    return json.loads(payload)


@pytest.mark.django_db
def test_desktop_notification_scope_is_shared_per_account(rf, authenticated_client, user, staff_user, event):
    account_scope = user.desktop_notification_scope()
    assert account_scope == User.objects.get(pk=user.pk).desktop_notification_scope()
    assert account_scope != staff_user.desktop_notification_scope()

    response = authenticated_client.get(reverse('eventyay_common:account.notifications'))
    doc = BeautifulSoup(response.content, 'lxml')
    assert doc.select_one('#desktop-notifications-form')['data-scope'] == account_scope

    assert video_config(rf, event, user)['notificationScope'] == account_scope
    assert video_config(rf, event, staff_user)['notificationScope'] == staff_user.desktop_notification_scope()
    assert video_config(rf, event, AnonymousUser())['notificationScope'] == ''

    with scope(event=event):
        linked = User.objects.create(event=event, token_id=encode_email(user.email))
        unlinked = User.objects.create(event=event, client_id='anonymous-client')
        personal = linked.serialize_public(include_personal_data=True)
        assert personal['desktop_notification_scope'] == account_scope
        assert 'desktop_notification_settings' not in personal
        assert 'desktop_notification_scope' not in unlinked.serialize_public(include_personal_data=True)


@pytest.mark.django_db
def test_desktop_notification_refresh_uses_current_profile_revision(
    user, event, django_capture_on_commit_callbacks
):
    user.profile = {'video_profile_revision': 2}
    user.desktop_notifications_enabled = False
    user.desktop_notification_sounds = True
    user.save(update_fields=['profile', 'desktop_notifications_enabled', 'desktop_notification_sounds'])
    token = encode_email(user.email)
    with scopes_disabled():
        persona = User.objects.create(
            event=event,
            token_id=token,
            profile={'display_name': 'Test User', 'contact_email': user.email},
        )
    stale = User.objects.get(pk=user.pk)
    stale.fullname = 'Old Name'
    stale.profile = {'video_profile_revision': 0}
    sent = []

    class RecordingLayer:
        async def group_send(self, group, message):
            sent.append((group, message))

    with patch(
        'eventyay.base.services.user.get_channel_layer',
        return_value=RecordingLayer(),
    ):
        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            schedule_account_desktop_notification_refresh(stale)
        for callback in callbacks:
            if getattr(callback, 'persona_profile_refresh', False):
                callback()

    persona_messages = [
        message
        for group, message in sent
        if group == GROUP_USER.format(id=persona.pk)
    ]
    assert persona_messages
    assert persona_messages[0]['data']['profile_revision'] == 2
    assert persona_messages[0]['data']['account_name'] == 'Test User'
    assert persona_messages[0]['data']['desktop_notification_settings'] == {
        'notify': False,
        'playSounds': True,
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    'payload',
    [
        {'notifications_send': 'off'},
        {'mail:eventyay.event.order.placed': 'off'},
    ],
)
def test_legacy_email_form_posted_to_notifications_url_still_saves_email_options(
    authenticated_client, user, payload
):
    user.notifications_send = True
    user.desktop_notifications_enabled = True
    user.desktop_notification_sounds = True
    user.save(
        update_fields=[
            'notifications_send',
            'desktop_notifications_enabled',
            'desktop_notification_sounds',
        ]
    )
    mail_setting = None
    if 'mail:eventyay.event.order.placed' in payload:
        mail_setting = user.notification_settings.create(
            method='mail',
            event=None,
            action_type='eventyay.event.order.placed',
            enabled=True,
        )
    url = reverse('eventyay_common:account.notifications')

    response = authenticated_client.post(url, payload)

    assert response.status_code == 302
    assert response.url == reverse('eventyay_common:account.email-options')
    user.refresh_from_db()
    if 'notifications_send' in payload:
        assert user.notifications_send is False
    if mail_setting is not None:
        mail_setting.refresh_from_db()
        assert mail_setting.enabled is False
    assert user.desktop_notifications_enabled is True
    assert user.desktop_notification_sounds is True


@pytest.mark.django_db
def test_unsaved_account_settings_do_not_override_browser_defaults(user):
    assert user.desktop_notifications_enabled is None
    assert user.desktop_notification_settings() is None


def test_desktop_notifications_stay_wired_where_video_sends_them():
    chat = (REPO_APP / 'webapp/video/src/store/chat.js').read_text(encoding='utf-8')
    janus = (REPO_APP / 'webapp/video/src/components/janus/JanusVideoroom.vue').read_text(encoding='utf-8')
    preferences = (REPO_APP / 'webapp/video/src/views/preferences/index.vue').read_text(encoding='utf-8')
    store = (REPO_APP / 'webapp/video/src/store/index.js').read_text(encoding='utf-8')
    notifications = (REPO_APP / 'webapp/video/src/store/notifications.js').read_text(encoding='utf-8')
    account_js = (REPO_APP / 'static/eventyay-common/js/desktop-notifications.js').read_text(encoding='utf-8')
    email_html = (REPO_APP / 'base/templates/pretixbase/email/notification.html').read_text(encoding='utf-8')
    email_txt = (REPO_APP / 'base/templates/pretixbase/email/notification.txt').read_text(encoding='utf-8')
    sound = REPO_APP / 'webapp/video/public/notify.wav'

    assert "dispatch('notifications/createDesktopNotification'" in chat
    assert 'const joinedChannel = state.joinedChannels.find(c => c.id === channelId)' in chat
    assert 'const channel = joinedChannel || (getters.automaticallyJoinedChannels.includes(channelId) ? {id: channelId} : null)' in chat
    assert 'tag: channel.id' in chat
    assert "dispatch('notifications/createDesktopNotification'" in janus
    assert 'notificationSettings' not in preferences
    assert 'Desktop Notifications' not in preferences
    assert 'desktop_notification_settings?.notify === false' in preferences
    assert 'profile_revision' not in preferences
    assert 'accountNotificationsOff' in preferences
    assert 'Open notification settings' in preferences
    assert 'btn-enable-desktop-notifications' in preferences
    assert "dispatch('notifications/applyAccountSettings'" in store
    assert store.count("dispatch('notifications/setAccountScope'") == 2
    assert 'accountSettingsOverrideCache' in notifications
    assert 'event.preventDefault()' not in account_js
    assert "form.addEventListener('submit', () => {" in account_js
    assert sound.is_file()
    assert 'your email options' in email_html
    assert 'your email options' in email_txt
    assert 'notification settings' not in email_html
    assert 'notification settings' not in email_txt
