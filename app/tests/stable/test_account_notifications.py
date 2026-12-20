from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from bs4 import BeautifulSoup
from django.contrib.auth.models import AnonymousUser
from django.urls import resolve, reverse

from eventyay.eventyay_common.navigation import get_account_navigation

REPO_APP = Path(__file__).resolve().parents[2] / 'eventyay'


def test_desktop_notifications_require_login(rf):
    url = reverse('eventyay_common:account.desktop-notifications')
    request = rf.get(url)
    request.user = AnonymousUser()
    response = resolve(url).func(request)

    assert response.status_code == 302
    location = urlsplit(response.url)
    assert location.path == reverse('auth.login')
    assert parse_qs(location.query)['next'] == [url]


@pytest.mark.parametrize('page', ['account.desktop-notifications', 'account.notifications'])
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
    response = authenticated_client.get(reverse('eventyay_common:account.desktop-notifications'))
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
    response = authenticated_client.get(reverse('eventyay_common:account.notifications'))
    doc = BeautifulSoup(response.content, 'lxml')

    assert doc.h1.get_text(strip=True) == 'Email options'
    assert doc.select_one('[name=notifications_send]')
    assert not doc.select_one('#desktop-notifications-form')


@pytest.mark.django_db
@pytest.mark.parametrize('enabled', [False, True])
def test_email_toggle_still_saves_and_logs(authenticated_client, user, enabled):
    user.notifications_send = not enabled
    user.save(update_fields=['notifications_send'])
    url = reverse('eventyay_common:account.notifications')

    response = authenticated_client.post(url, {'notifications_send': 'on' if enabled else 'off'})

    assert response.status_code == 302
    assert response.url == url
    user.refresh_from_db()
    assert user.notifications_send is enabled
    action = user.all_logentries.order_by('-datetime', '-id').values_list('action_type', flat=True).first()
    assert action == f'eventyay.user.settings.notifications.{"enabled" if enabled else "disabled"}'


@pytest.mark.django_db
def test_desktop_notification_settings_save_on_the_account(authenticated_client, user):
    url = reverse('eventyay_common:account.desktop-notifications')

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
def test_unsaved_account_settings_do_not_override_browser_defaults(user):
    assert user.desktop_notifications_enabled is None
    assert user.desktop_notification_settings() is None


def test_desktop_notifications_stay_wired_where_video_sends_them():
    chat = (REPO_APP / 'webapp/video/src/store/chat.js').read_text(encoding='utf-8')
    janus = (REPO_APP / 'webapp/video/src/components/janus/JanusVideoroom.vue').read_text(encoding='utf-8')
    preferences = (REPO_APP / 'webapp/video/src/views/preferences/index.vue').read_text(encoding='utf-8')
    store = (REPO_APP / 'webapp/video/src/store/index.js').read_text(encoding='utf-8')
    sound = REPO_APP / 'webapp/video/public/notify.wav'

    assert "dispatch('notifications/createDesktopNotification'" in chat
    assert 'const joinedChannel = state.joinedChannels.find(c => c.id === channelId)' in chat
    assert "dispatch('notifications/createDesktopNotification'" in janus
    assert 'notificationSettings' not in preferences
    assert "dispatch('notifications/applyAccountSettings'" in store
    assert sound.is_file()
