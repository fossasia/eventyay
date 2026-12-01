import json
import re
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from asgiref.sync import async_to_sync
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.test import RequestFactory
from django.utils import timezone
from django.utils.html import format_html
from django_scopes import scopes_disabled

from eventyay.base.models import Event, Team
from eventyay.base.models.auth import public_profile
from eventyay.base.services.user import (
    _has_meaningful_public_profile,
    get_account_label_for_video_user,
    get_user,
    list_users,
    refresh_account_hash_cache,
    resolve_account_fields_by_token_ids,
    resolve_platform_user_by_token_id,
    update_user,
)
from eventyay.common.signals import user_dashboard_links
from eventyay.eventyay_common.utils import encode_email
from eventyay.features.live.exceptions import ConsumerException
from eventyay.features.live.modules.auth import AuthModule
from eventyay.features.live.modules.room import RoomModule
from eventyay.multidomain.views import VideoSPAView


User = get_user_model()
search_users = getattr(list_users, 'func', list_users)


def _extract_injected_eventyay(html: str) -> dict:
    match = re.search(r'<script>window\.eventyay=(\{.*?\})</script>', html)
    assert match is not None, 'window.eventyay script block not found'
    return json.loads(match.group(1))


@pytest.mark.django_db
def test_video_spa_injects_account_label_and_sorted_dashboard_links(organizer, event, user, monkeypatch):
    user.fullname = 'AccountOwner Name'
    user.profile = {'display_name': 'PublicAlias'}
    user.save(update_fields=['fullname', 'profile'])

    monkeypatch.setattr('eventyay.multidomain.views.settings.VITE_DEV_MODE', False)
    monkeypatch.setattr(
        'eventyay.multidomain.views.VIDEO_DIST_DIR',
        MagicMock(
            __truediv__=lambda self, name: MagicMock(
                is_file=lambda: True,
                read_text=lambda: '<html><head></head><body><script src="/app.js"></script></body></html>',
            )
        ),
    )

    def shifts_receiver(sender, **kwargs):
        return format_html(
            '<a href="/common/my-shifts/" class="dropdown-item"><i class="fa fa-calendar-check-o"></i> {}</a>',
            'My shifts',
        )

    def exhibitions_receiver(sender, **kwargs):
        return format_html(
            '<a class="dropdown-item" href="/common/my-exhibitions/">'
            '<i class="fa fa-building-o"></i> <span class="sr-only"><em>Skip</em></span>{}</a>',
            'My exhibitions',
        )

    def failing_receiver(sender, **kwargs):
        raise RuntimeError('plugin unavailable')

    def script_injection_receiver(sender, **kwargs):
        return format_html(
            '<a class="dropdown-item" href="/common/xss/"><i class="fa fa-tag"></i> {}</a>',
            'X</script><script>alert(1)</script>',
        )

    def invalid_url_receiver(sender, **kwargs):
        return '<a class="dropdown-item" href="https://[invalid"><i class="fa fa-ban"></i> Invalid</a>'

    def hidden_anchor_receiver(sender, **kwargs):
        return '<a class="dropdown-item sr-only" href="/common/hidden/"><i class="fa fa-ban"></i> Hidden</a>'

    def unsafe_receiver(sender, **kwargs):
        return '<a class="dropdown-item" href="javascript:alert(1)"><i class="fa fa-bug"></i> Bad</a>'

    monkeypatch.setattr(user_dashboard_links, 'receivers', [])
    user_dashboard_links.sender_receivers_cache.clear()
    user_dashboard_links.connect(shifts_receiver, dispatch_uid='test_video_spa_shifts')
    user_dashboard_links.connect(exhibitions_receiver, dispatch_uid='test_video_spa_exhibitions')
    user_dashboard_links.connect(failing_receiver, dispatch_uid='test_video_spa_failing')
    user_dashboard_links.connect(script_injection_receiver, dispatch_uid='test_video_spa_xss')
    user_dashboard_links.connect(invalid_url_receiver, dispatch_uid='test_video_spa_invalid_url')
    user_dashboard_links.connect(hidden_anchor_receiver, dispatch_uid='test_video_spa_hidden_anchor')
    user_dashboard_links.connect(unsafe_receiver, dispatch_uid='test_video_spa_unsafe')
    try:
        request = RequestFactory().get(f'/{organizer.slug}/{event.slug}/video')
        request.user = user
        request.session = MagicMock(session_key=None)
        response = VideoSPAView.as_view(is_organizer=False)(
            request, organizer=organizer.slug, event=event.slug
        )
        assert response.status_code == 200
        html_body = response.content.decode('utf-8')
        assert '</script><script>alert(1)</script>' not in html_body
        injected = _extract_injected_eventyay(html_body)

        # Top nav must receive the short account label (truncated to 11 chars + ellipsis), not PublicAlias.
        assert injected['isAuthenticated'] is True
        assert injected['userLabel'] == 'AccountOwne…'
        assert [link['label'] for link in injected['userDashboardLinks']] == [
            'My exhibitions',
            'My shifts',
            'X</script><script>alert(1)</script>',
        ]
        assert injected['userDashboardLinks'][0] == {
            'href': '/common/my-exhibitions/',
            'icon': 'fa fa-building-o',
            'label': 'My exhibitions',
        }
        assert injected['userDashboardLinks'][1] == {
            'href': '/common/my-shifts/',
            'icon': 'fa fa-calendar-check-o',
            'label': 'My shifts',
        }

        anon_request = RequestFactory().get(f'/{organizer.slug}/{event.slug}/video')
        anon_request.user = AnonymousUser()
        anon_request.session = MagicMock(session_key=None)
        anon_response = VideoSPAView.as_view(is_organizer=False)(
            anon_request, organizer=organizer.slug, event=event.slug
        )
        anon_injected = _extract_injected_eventyay(anon_response.content.decode('utf-8'))
        assert anon_injected['isAuthenticated'] is False
        assert anon_injected['userLabel'] == ''
        assert anon_injected['userDashboardLinks'] == []
    finally:
        user_dashboard_links.disconnect(dispatch_uid='test_video_spa_shifts')
        user_dashboard_links.disconnect(dispatch_uid='test_video_spa_exhibitions')
        user_dashboard_links.disconnect(dispatch_uid='test_video_spa_failing')
        user_dashboard_links.disconnect(dispatch_uid='test_video_spa_xss')
        user_dashboard_links.disconnect(dispatch_uid='test_video_spa_invalid_url')
        user_dashboard_links.disconnect(dispatch_uid='test_video_spa_hidden_anchor')
        user_dashboard_links.disconnect(dispatch_uid='test_video_spa_unsafe')
        user_dashboard_links.sender_receivers_cache.clear()


@pytest.mark.django_db
def test_video_public_profile_is_unified_across_organizer_public_and_events(organizer, event, user):
    now = timezone.now()
    second_event = Event.objects.create(
        organizer=organizer,
        name='Second Event',
        slug='secondevent',
        date_from=now + timedelta(days=40),
        date_to=now + timedelta(days=42),
        currency='USD',
        locale='en',
        is_public=True,
        live=True,
        email='second@example.com',
    )
    team = Team.objects.create(organizer=organizer, name='Orga Team', all_events=True, can_change_event_settings=True)
    team.members.add(user)

    with scopes_disabled():
        orga_user = get_user(event, with_platform_user=user, is_organizer=True)
        public_user = get_user(event, with_platform_user=user, is_organizer=False)
        second_event_user = get_user(second_event, with_platform_user=user, is_organizer=False)

        assert orga_user.pk != public_user.pk
        assert orga_user.profile['display_name'] == 'Test User'
        assert public_user.profile['display_name'] == 'Test User'
        assert second_event_user.profile['display_name'] == 'Test User'

        # Updating public profile from public video updates platform account + organizer + second event rows
        # while keeping server-only contact_email intact.
        update_user(
            event.id,
            public_user.id,
            data={
                'profile': {
                    'display_name': 'Unified Public Name',
                    'avatar': {'identicon': 'custom-id'},
                    'contact_email': 'spoof@example.invalid',
                }
            },
            is_admin=False,
            serialize=False,
        )

        user.refresh_from_db()
        orga_user.refresh_from_db()
        public_user.refresh_from_db()
        second_event_user.refresh_from_db()

        assert public_profile(user.profile) == {
            'display_name': 'Unified Public Name',
            'avatar': {'identicon': 'custom-id'},
        }
        assert user.profile['_profile_initialized'] is True
        for scoped_user in (orga_user, public_user, second_event_user):
            assert scoped_user.profile['display_name'] == 'Unified Public Name'
            assert scoped_user.profile['avatar'] == {'identicon': 'custom-id'}
            assert scoped_user.profile['contact_email'] == user.email

        # Non-string display_name must be rejected before storing.
        with pytest.raises(ConsumerException):
            update_user(
                event.id,
                public_user.id,
                data={'profile': {'display_name': 123}},
                is_admin=False,
                serialize=False,
            )

        # Admin moderation edits stay scoped to that event row and survive reconnect.
        update_user(
            event.id,
            public_user.id,
            data={'profile': {'display_name': 'Moderated Name'}},
            is_admin=True,
            serialize=False,
        )
        user.refresh_from_db()
        assert user.profile['display_name'] == 'Unified Public Name'
        reconnected = get_user(event, with_platform_user=user, is_organizer=False)
        assert reconnected.profile['display_name'] == 'Moderated Name'
        assert 'avatar' not in reconnected.profile
        assert _has_meaningful_public_profile({'bio': 'Speaker bio'}) is True

        # Cleared public profile stays cleared across subsequent logins once initialized.
        update_user(
            event.id,
            public_user.id,
            data={'profile': {}},
            is_admin=False,
            serialize=False,
        )
        reconnected_cleared = get_user(event, with_platform_user=user, is_organizer=False)
        assert public_profile(reconnected_cleared.profile) == {}

        # Unverified standalone JWT login matching user's email hash cannot overwrite the global platform profile.
        token_only_event = Event.objects.create(
            organizer=organizer,
            name='Third Event',
            slug='thirdevent',
            date_from=now + timedelta(days=50),
            date_to=now + timedelta(days=52),
            currency='USD',
            locale='en',
            is_public=True,
            live=True,
            email='third@example.com',
        )
        token_only_user = get_user(
            token_only_event,
            with_token={
                'uid': encode_email(user.email),
                'profile': {'display_name': 'JWT Alias', '_platform_linked': True},
            },
            is_organizer=False,
        )
        assert token_only_user is not None
        assert not (token_only_user.profile or {}).get('_platform_linked')
        update_user(
            token_only_event.id,
            token_only_user.id,
            data={'profile': {'display_name': 'Tampered Name'}},
            is_admin=False,
            serialize=False,
        )
        user.refresh_from_db()
        assert public_profile(user.profile) == {}


@pytest.mark.django_db
def test_ambiguous_email_hash_is_rejected_for_account_linking(user, monkeypatch):
    User.objects.create_user(email='collision@example.com', fullname='Other User', password='password')
    cache.clear()
    monkeypatch.setattr('eventyay.base.services.user.encode_email', lambda _email: 'ABC1234')

    accounts = resolve_account_fields_by_token_ids(['ABC1234'])
    assert accounts['ABC1234']['ambiguous'] is True
    refresh_account_hash_cache(user.email, 'UpdatedWiki')
    assert resolve_platform_user_by_token_id('ABC1234') is None
    assert resolve_platform_user_by_token_id('ABC1234:orga') is None


@pytest.mark.django_db
def test_video_visibility_sync_and_organizer_identification(organizer, event, user):
    with scopes_disabled():
        orga_user = get_user(event, with_platform_user=user, is_organizer=True)
        public_user = get_user(event, with_platform_user=user, is_organizer=False)

    consumer = MagicMock()
    consumer.event = event
    consumer.event.has_permission_async = AsyncMock(return_value=True)
    consumer.event.config = {}
    consumer.user = public_user
    consumer.socket_id = 'sock-1'
    consumer.send_success = AsyncMock()
    consumer.send_error = AsyncMock()
    consumer.channel_layer = MagicMock()
    consumer.channel_layer.group_send = AsyncMock()

    module = AuthModule(consumer)
    with patch('channels.db.close_old_connections'):
        async_to_sync(module.set_publicly_visible)({'show_publicly': True})
    consumer.send_success.assert_awaited_once_with({'show_publicly': True})

    with scopes_disabled():
        user.refresh_from_db()
        orga_user.refresh_from_db()
        public_user.refresh_from_db()
        assert user.show_publicly is True
        assert orga_user.show_publicly is True
        assert public_user.show_publicly is True
        public_list = search_users(event_id=event.id, page=1, page_size=20, search_term='')
        assert {u['id'] for u in public_list['results']} >= {str(public_user.id)}

    consumer.send_success.reset_mock()
    with patch('channels.db.close_old_connections'):
        async_to_sync(module.set_publicly_visible)({'show_publicly': False})
    consumer.send_success.assert_awaited_once_with({'show_publicly': False})

    with scopes_disabled():
        user.refresh_from_db()
        orga_user.refresh_from_db()
        public_user.refresh_from_db()
        assert user.show_publicly is False
        assert orga_user.show_publicly is False
        assert public_user.show_publicly is False

        attendee_list = search_users(
            event_id=event.id,
            page=1,
            page_size=20,
            search_term='',
            include_private=False,
        )
        assert attendee_list['results'] == []

        organizer_list = search_users(
            event_id=event.id,
            page=1,
            page_size=20,
            search_term='',
            include_admin_info=True,
            include_private=True,
        )
        by_id = {u['id']: u for u in organizer_list['results']}
        assert str(public_user.id) in by_id
        assert str(orga_user.id) in by_id
        assert by_id[str(orga_user.id)]['email'] == user.email

        orga_token = f'{encode_email(user.email)}:orga'
        accounts = resolve_account_fields_by_token_ids([orga_token])
        assert accounts[orga_token]['email'] == user.email
        assert get_account_label_for_video_user(orga_user) == 'Test'

        # Visibility-hide room removal must reach normal attendees lacking ROOM_VIEWERS permission.
        viewer_consumer = MagicMock()
        viewer_consumer.event = event
        viewer_consumer.event.has_permission_async = AsyncMock(return_value=False)
        viewer_consumer.event.has_organizer_role_async = AsyncMock(return_value=False)
        viewer_consumer.user = MagicMock()
        viewer_consumer.send_json = AsyncMock()
        room_module = RoomModule(viewer_consumer)
        room_module._room_from_viewer_event = MagicMock(return_value=MagicMock())
        async_to_sync(room_module.push_viewer_removed)({
            'type': 'room.viewer.removed',
            'user_id': str(public_user.id),
            '_show_publicly': False,
            '_visibility_changed': True,
            '_room': 'room-1',
        })
        viewer_consumer.send_json.assert_awaited_once_with([
            'room.viewer.removed',
            {'user_id': str(public_user.id)},
        ])
