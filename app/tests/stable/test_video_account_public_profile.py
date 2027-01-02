from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
import pytest
from django.contrib.auth.models import AnonymousUser
from django.core import signing
from django.test import RequestFactory, override_settings
from django.utils import timezone
from django.utils.html import format_html
from django_scopes import scopes_disabled

from eventyay.base.models import Event, Room, RoomView
from eventyay.base.models.auth import User, public_profile
from eventyay.base.models.orders import Order
from eventyay.base.services.user import (
    _apply_public_identity,
    account_public_profile_defaults,
    get_public_users,
    get_user,
    list_users,
    public_display_names,
    publish_video_public_profile,
    publish_video_visibility,
    save_account_public_profile,
    set_account_show_publicly,
    sync_video_user_with_account_profile,
    update_user,
    video_broadcast_payload,
    video_visibility_room_messages,
    video_visibility_room_targets,
)
from eventyay.base.templatetags.eventsignal import profile_dropdown_plugin_links
from eventyay.base.public_profile import (
    VISIBILITY_ANONYMOUS,
    VISIBILITY_PRIVATE,
    VISIBILITY_PUBLIC,
    resolve_join_identity,
)
from eventyay.common.signals import user_dashboard_links
from eventyay.common.templatetags.event_tags import short_user_label
from eventyay.eventyay_common.utils import encode_email
from eventyay.features.integrations.zoom.views import MeetingView
from eventyay.features.live.channels import GROUP_EVENT, GROUP_USER
from eventyay.features.live.exceptions import ConsumerException
from eventyay.features.live.modules.jitsi import JitsiModule


fetch_users = getattr(get_public_users, 'func', get_public_users)
search_users = getattr(list_users, 'func', list_users)
read_display_names = getattr(public_display_names, 'func', public_display_names)


def _video_user(event, token_id, name, email, show_publicly=False, avatar=None):
    profile = {'display_name': name, 'contact_email': email}
    if avatar is not None:
        profile['avatar'] = avatar
    return User.objects.create(
        event=event,
        token_id=token_id,
        show_publicly=show_publicly,
        profile=profile,
    )


@pytest.mark.django_db
def test_organizer_and_public_video_share_one_profile(event):
    """The account public profile is what both video areas show."""
    with scopes_disabled():
        account = User.objects.create_user(
            email='hong@example.com',
            password='x',
            fullname='Hong Phuc Dang',
        )
        token = encode_email(account.email)
        public = _video_user(
            event,
            token,
            'Public Nick',
            account.email,
            show_publicly=True,
            avatar={'identicon': 'p'},
        )
        public.last_login = timezone.now()
        public.save(update_fields=['last_login'])
        orga = _video_user(event, f'{token}:orga', account.fullname, account.email, show_publicly=False)

        sync_video_user_with_account_profile(orga, account)

        public.refresh_from_db()
        orga.refresh_from_db()
        account.refresh_from_db()
        assert public.profile['display_name'] == 'Public Nick'
        assert orga.profile['display_name'] == 'Public Nick'
        assert orga.profile['avatar'] == {'identicon': 'p'}
        assert public.show_publicly is False
        assert orga.show_publicly is False
        assert account.profile['display_name'] == 'Public Nick'
        assert account.profile['video_show_publicly'] is False
        assert 'video_show_publicly' not in public_profile(account.profile)
        assert short_user_label(account) == 'Hong'

        personal = orga.serialize_public(include_personal_data=True)
        assert personal['account_name'] == 'Hong Phuc Dang'
        assert 'account_name' not in orga.serialize_public()

        update_user(
            event.id,
            orga.id,
            data={'profile': {'display_name': 'Stage Name', 'avatar': {'identicon': 's'}}},
            serialize=False,
        )
        public.refresh_from_db()
        account.refresh_from_db()
        assert public.profile['display_name'] == 'Stage Name'
        assert public.profile['avatar'] == {'identicon': 's'}
        assert account.profile['display_name'] == 'Stage Name'
        assert public.show_publicly is False

        orga.refresh_from_db()
        orga.show_publicly = False
        orga.save(update_fields=['show_publicly'])
        publish_video_public_profile(orga, include_visibility=True)
        public.refresh_from_db()
        account.refresh_from_db()
        assert public.show_publicly is False
        assert account.profile['video_show_publicly'] is False


@pytest.mark.django_db
def test_public_profile_is_shared_across_events(event, organizer):
    with scopes_disabled():
        account = User.objects.create_user(
            email='shared@example.com',
            password='x',
            fullname='Shared Person',
        )
        token = encode_email(account.email)
        now = timezone.now()
        other = Event.objects.create(
            organizer=organizer,
            name='Other Event',
            slug='otherevent',
            date_from=now + timedelta(days=10),
            date_to=now + timedelta(days=12),
            currency='USD',
            locale='en',
            is_public=True,
            live=True,
            email='other@example.com',
        )
        here = _video_user(event, token, 'Shared Nick', account.email, show_publicly=True)
        there = _video_user(other, token, 'Other Nick', account.email, show_publicly=False)
        here.last_login = timezone.now()
        here.save(update_fields=['last_login'])

        sync_video_user_with_account_profile(here, account)

        there.refresh_from_db()
        here.refresh_from_db()
        account.refresh_from_db()
        assert there.profile['display_name'] == 'Shared Nick'
        assert there.show_publicly is False
        assert here.show_publicly is False
        assert account.profile['video_show_publicly'] is False


@pytest.mark.django_db
def test_explicit_account_visibility_wins_over_a_private_persona(event, organizer):
    with scopes_disabled():
        account = User.objects.create_user(
            email='explicit@example.com',
            password='x',
            fullname='Explicit Person',
            profile={'display_name': 'Explicit Nick', 'video_show_publicly': True},
        )
        token = encode_email(account.email)
        now = timezone.now()
        other = Event.objects.create(
            organizer=organizer,
            name='Explicit Other',
            slug='explicit-other',
            date_from=now + timedelta(days=10),
            date_to=now + timedelta(days=12),
            currency='USD',
            locale='en',
            is_public=True,
            live=True,
            email='explicit-other@example.com',
        )
        here = _video_user(event, token, 'Explicit Nick', account.email, show_publicly=True)
        there = _video_user(other, token, 'Explicit Nick', account.email, show_publicly=False)

        sync_video_user_with_account_profile(here, account)

        here.refresh_from_db()
        there.refresh_from_db()
        account.refresh_from_db()
        assert here.show_publicly is True
        assert there.show_publicly is True
        assert account.profile['video_show_publicly'] is True


@pytest.mark.django_db
def test_visibility_change_notifies_rooms_for_every_changed_profile(event, organizer):
    with scopes_disabled():
        account = User.objects.create_user(
            email='rooms@example.com',
            password='x',
            fullname='Room Person',
        )
        token = encode_email(account.email)
        now = timezone.now()
        other = Event.objects.create(
            organizer=organizer,
            name='Room Other',
            slug='room-other',
            date_from=now + timedelta(days=10),
            date_to=now + timedelta(days=12),
            currency='USD',
            locale='en',
            is_public=True,
            live=True,
            email='room-other@example.com',
        )
        here = _video_user(event, token, 'Room Nick', account.email, show_publicly=True)
        there = _video_user(other, token, 'Room Nick', account.email, show_publicly=True)
        here_room = Room.objects.create(event=event, name='Here Hall')
        there_room = Room.objects.create(event=other, name='There Hall')
        RoomView.objects.create(room=here_room, user=here)
        RoomView.objects.create(room=there_room, user=there)

        here.show_publicly = False
        publish_video_visibility(here)
        notes = video_visibility_room_targets(here, previous_show=True)

        rooms_by_user = {persona.id: set(room_ids) for persona, room_ids in notes}
        assert rooms_by_user[here.id] == {here_room.id}
        assert rooms_by_user[there.id] == {there_room.id}

        messages = video_visibility_room_messages(here, previous_show=True)
        messages_by_user = {notice['user_id']: notice for notice in messages}
        assert set(messages_by_user[str(here.id)]['room_ids']) == {str(here_room.id)}
        assert messages_by_user[str(here.id)]['user']['profile']['display_name'] == 'Room Nick'
        assert set(messages_by_user[str(there.id)]['room_ids']) == {str(there_room.id)}


@pytest.mark.django_db
def test_order_email_alone_does_not_attach_a_persona_to_an_account(event):
    """A ticket link hashes the purchaser address. That is not account ownership."""
    with scopes_disabled():
        account = User.objects.create_user(
            email='owner@example.com',
            password='x',
            fullname='Owner Name',
        )
        mixed = 'Owner@Example.com'
        Order.objects.create(
            event=event,
            code='MIX01',
            email=mixed,
            status=Order.STATUS_PAID,
            total=0,
            expires=timezone.now() + timedelta(days=1),
        )
        persona = _video_user(event, encode_email(mixed), 'Order Nick', account.email, show_publicly=True)
        owned = _video_user(event, encode_email(account.email), 'Account Nick', account.email)
        sync_video_user_with_account_profile(persona)
        persona.refresh_from_db()
        owned.refresh_from_db()
        account.refresh_from_db()
        assert persona.profile['display_name'] == 'Order Nick'
        assert owned.profile['display_name'] == 'Account Nick'
        assert account.profile.get('display_name') != 'Order Nick'
        assert persona.serialize_public(include_personal_data=True)['account_name'] == ''


@pytest.mark.django_db
def test_account_email_case_variant_still_matches(event):
    with scopes_disabled():
        account = User.objects.create_user(
            email='Owner@Example.com',
            password='x',
            fullname='Owner Name',
        )
        persona = _video_user(
            event,
            encode_email(account.email.lower()),
            'Lower Nick',
            account.email,
            show_publicly=True,
        )
        sync_video_user_with_account_profile(persona)
        account.refresh_from_db()
        assert account.profile['display_name'] == 'Lower Nick'
        assert persona.serialize_public(include_personal_data=True)['account_name'] == 'Owner Name'


@pytest.mark.django_db
def test_ticket_persona_without_account_keeps_its_own_profile(event):
    with scopes_disabled():
        lonely = _video_user(event, 'ticket-only', 'Walk In', 'walkin@example.invalid', show_publicly=True)
        sync_video_user_with_account_profile(lonely)
        lonely.refresh_from_db()
        assert lonely.profile['display_name'] == 'Walk In'
        assert lonely.show_publicly is True
        assert lonely.serialize_public(include_personal_data=True)['account_name'] == ''


@pytest.mark.django_db
def test_login_does_not_overwrite_a_persona_with_another_contact(event):
    with scopes_disabled():
        account = User.objects.create_user(
            email='owner@example.com',
            password='x',
            fullname='Owner Name',
        )
        persona = _video_user(
            event,
            encode_email(account.email),
            'Other Nick',
            'other-owner@example.com',
        )
        logged_in = get_user(event, with_platform_user=account, is_organizer=False)
        persona.refresh_from_db()
        account.refresh_from_db()
        assert logged_in.id == persona.id
        assert persona.profile['display_name'] == 'Other Nick'
        assert persona.profile['contact_email'] == 'other-owner@example.com'
        assert account.profile.get('display_name') != 'Other Nick'


@pytest.mark.django_db
def test_login_reuses_one_video_user_and_keeps_the_account_name(event):
    with scopes_disabled():
        account = User.objects.create_user(
            email='login@example.com',
            password='x',
            fullname='Login Person',
        )
        created = get_user(event, with_platform_user=account, is_organizer=False)
        again = get_user(event, with_platform_user=account, is_organizer=False)
        assert created.id == again.id
        assert created.profile['display_name'] == 'Login Person'
        assert created.serialize_public(include_personal_data=True)['account_name'] == 'Login Person'


@pytest.mark.django_db
def test_moderators_see_the_account_name(event):
    with scopes_disabled():
        account = User.objects.create_user(
            email='mod@example.com',
            password='x',
            fullname='Moderation Name',
        )
        token = encode_email(account.email)
        video_user = _video_user(event, token, 'Public Nick', account.email, show_publicly=True)
        sync_video_user_with_account_profile(video_user, account)

        admin_rows = fetch_users(event.id, ids=[video_user.id], include_admin_info=True)
        assert admin_rows[0]['account_name'] == 'Moderation Name'
        assert admin_rows[0]['profile']['display_name'] == 'Public Nick'
        assert 'contact_email' not in admin_rows[0]['profile']

        public_rows = fetch_users(event.id, ids=[video_user.id])
        assert 'account_name' not in public_rows[0]


@pytest.mark.django_db
def test_moderators_do_not_treat_a_ticket_email_as_the_account(event):
    """A contact email can name an account the token does not belong to."""
    with scopes_disabled():
        account = User.objects.create_user(
            email='ticket-owner@example.com',
            password='x',
            fullname='Ticket Owner',
        )
        persona = _video_user(
            event,
            'ticket-buyer-1',
            'Ticket Nick',
            account.email,
            show_publicly=True,
        )

        admin_rows = fetch_users(event.id, ids=[persona.id], include_admin_info=True)

        assert admin_rows[0]['email'] == account.email
        assert admin_rows[0]['account_name'] == ''


@pytest.mark.django_db
def test_moderator_profile_edit_stays_on_this_event(event, organizer):
    with scopes_disabled():
        account = User.objects.create_user(
            email='owned@example.com',
            password='x',
            fullname='Owned Name',
        )
        token = encode_email(account.email)
        now = timezone.now()
        other = Event.objects.create(
            organizer=organizer,
            name='Other Event',
            slug='mod-other',
            date_from=now + timedelta(days=10),
            date_to=now + timedelta(days=12),
            currency='USD',
            locale='en',
            is_public=True,
            live=True,
            email='other@example.com',
        )
        here = _video_user(event, token, 'Public Nick', account.email)
        there = _video_user(other, token, 'Public Nick', account.email)
        sync_video_user_with_account_profile(here, account)

        update_user(
            event.id,
            here.id,
            data={'profile': {'display_name': 'Moderator Edit'}},
            is_admin=True,
            serialize=False,
        )
        here.refresh_from_db()
        there.refresh_from_db()
        account.refresh_from_db()
        assert here.profile['display_name'] == 'Moderator Edit'
        assert here.profile['video_display_name_override'] is True
        assert 'video_display_name_override' not in public_profile(here.profile)
        assert there.profile['display_name'] == 'Public Nick'
        assert account.profile.get('display_name') == 'Public Nick'

        sync_video_user_with_account_profile(here, account)
        here.refresh_from_db()
        there.refresh_from_db()
        account.refresh_from_db()
        assert here.profile['display_name'] == 'Moderator Edit'
        assert there.profile['display_name'] == 'Public Nick'
        assert account.profile.get('display_name') == 'Public Nick'

        update_user(
            event.id,
            here.id,
            data={'profile': {'display_name': 'Own Name'}},
            serialize=False,
        )
        here.refresh_from_db()
        there.refresh_from_db()
        account.refresh_from_db()
        assert here.profile['display_name'] == 'Own Name'
        assert 'video_display_name_override' not in here.profile
        assert there.profile['display_name'] == 'Own Name'
        assert account.profile.get('display_name') == 'Own Name'


@pytest.mark.django_db
def test_sync_reloads_a_persona_before_writing_the_account_profile(event):
    with scopes_disabled():
        account = User.objects.create_user(
            email='reload@example.com',
            password='x',
            fullname='Reload Name',
        )
        persona = _video_user(event, encode_email(account.email), 'Public Nick', account.email)
        sync_video_user_with_account_profile(persona, account)
        stale = User.objects.get(pk=persona.pk)
        update_user(
            event.id,
            persona.id,
            data={'profile': {'display_name': 'Moderator Edit'}},
            is_admin=True,
            serialize=False,
        )

        _apply_public_identity(
            stale,
            {
                'display_name': 'Public Nick',
                'avatar': {'identicon': 'a'},
                'show_publicly': True,
            },
        )

        persona.refresh_from_db()
        assert persona.profile['display_name'] == 'Moderator Edit'
        assert persona.profile['video_display_name_override'] is True


@pytest.mark.django_db
def test_moderator_update_carries_the_profile_revision(event):
    with scopes_disabled():
        account = User.objects.create_user(
            email='revision@example.com',
            password='x',
            fullname='Revision Name',
        )
        persona = _video_user(event, encode_email(account.email), 'Public Nick', account.email)
        sync_video_user_with_account_profile(persona, account)
        account.refresh_from_db()
        edited = update_user(
            event.id,
            persona.id,
            data={'profile': {'display_name': 'Moderator Edit'}},
            is_admin=True,
            serialize=False,
        )
        payload = video_broadcast_payload(edited, edited.serialize_public())

        assert payload['profile']['display_name'] == 'Moderator Edit'
        assert payload['profile_revision'] == account.profile['video_profile_revision']


@pytest.mark.django_db
def test_visibility_change_accepts_a_non_object_account_profile(event):
    with scopes_disabled():
        account = User.objects.create_user(
            email='shaped@example.com',
            password='x',
            fullname='Shaped Name',
            profile=['not-a-profile'],
        )
        persona = _video_user(
            event,
            encode_email(account.email),
            'Shaped Nick',
            account.email,
            show_publicly=True,
        )
        persona.show_publicly = False
        publish_video_visibility(persona)

        persona.refresh_from_db()
        account.refresh_from_db()
        assert persona.show_publicly is False
        assert account.profile['video_show_publicly'] is False


@pytest.mark.django_db
def test_different_contact_email_is_not_the_same_account(event):
    with scopes_disabled():
        account = User.objects.create_user(
            email='owner@example.com',
            password='x',
            fullname='Owner Name',
        )
        other = User.objects.create_user(
            email='other-owner@example.com',
            password='x',
            fullname='Other Owner',
        )
        owned = _video_user(event, encode_email(account.email), 'Owner Nick', account.email)
        stranger = _video_user(
            event,
            encode_email(account.email) + '-x',
            'Stranger Nick',
            other.email,
        )
        stranger.token_id = encode_email(account.email)
        stranger.save(update_fields=['token_id'])
        guest = _video_user(event, 'pseudonym-token', 'Guest Nick', account.email)

        sync_video_user_with_account_profile(owned, account)
        stranger.refresh_from_db()
        guest.refresh_from_db()
        account.refresh_from_db()
        assert stranger.profile['display_name'] == 'Stranger Nick'
        assert guest.profile['display_name'] == 'Guest Nick'
        assert account.profile['display_name'] == 'Owner Nick'


@pytest.mark.django_db
def test_visibility_toggle_keeps_stored_name_when_display_name_is_empty(event, organizer):
    with scopes_disabled():
        account = User.objects.create_user(
            email='visible@example.com',
            password='x',
            fullname='Visible Person',
            profile={'display_name': 'Kept Name', 'video_show_publicly': True},
        )
        token = encode_email(account.email)
        now = timezone.now()
        other = Event.objects.create(
            organizer=organizer,
            name='Visibility Other',
            slug='visibility-other',
            date_from=now + timedelta(days=10),
            date_to=now + timedelta(days=12),
            currency='USD',
            locale='en',
            is_public=True,
            live=True,
            email='visibility-other@example.com',
        )
        cleared = _video_user(event, token, '', account.email, show_publicly=True)
        sibling = _video_user(
            other,
            token,
            'Kept Name',
            account.email,
            show_publicly=True,
            avatar={'identicon': 'k'},
        )
        cleared.show_publicly = False
        cleared.profile = {'display_name': 'Stale Name', 'contact_email': account.email}
        cleared.save(update_fields=['show_publicly'])
        publish_video_visibility(cleared)

        cleared.refresh_from_db()
        sibling.refresh_from_db()
        account.refresh_from_db()
        assert cleared.show_publicly is False
        assert cleared.profile['display_name'] == ''
        assert sibling.show_publicly is False
        assert sibling.profile['display_name'] == 'Kept Name'
        assert sibling.profile['avatar'] == {'identicon': 'k'}
        assert account.profile['display_name'] == 'Kept Name'
        assert account.profile['video_show_publicly'] is False


@pytest.mark.django_db
def test_sync_keeps_a_visibility_change_made_after_the_account_was_loaded(event):
    """A login that already holds the public flag must not write that flag back."""
    with scopes_disabled():
        account = User.objects.create_user(
            email='race@example.com',
            password='x',
            fullname='Race Person',
            profile={'display_name': 'Race Nick', 'video_show_publicly': True},
        )
        token = encode_email(account.email)
        persona = _video_user(event, token, 'Race Nick', account.email, show_publicly=True)
        stale = User.objects.get(pk=account.pk)
        account.profile = {'display_name': 'Race Nick', 'video_show_publicly': False}
        account.save(update_fields=['profile'])
        persona.show_publicly = False
        persona.save(update_fields=['show_publicly'])

        sync_video_user_with_account_profile(persona, stale)

        persona.refresh_from_db()
        account.refresh_from_db()
        stale.refresh_from_db()
        assert persona.show_publicly is False
        assert account.profile['video_show_publicly'] is False
        assert stale.profile['video_show_publicly'] is False


@pytest.mark.django_db
def test_connected_sibling_receives_the_published_profile(
    event, organizer, django_capture_on_commit_callbacks
):
    with scopes_disabled():
        account = User.objects.create_user(
            email='live@example.com',
            password='x',
            fullname='Live Person',
        )
        token = encode_email(account.email)
        now = timezone.now()
        other = Event.objects.create(
            organizer=organizer,
            name='Live Other',
            slug='live-other',
            date_from=now + timedelta(days=10),
            date_to=now + timedelta(days=12),
            currency='USD',
            locale='en',
            is_public=True,
            live=True,
            email='live-other@example.com',
        )
        here = _video_user(event, token, 'First Nick', account.email, show_publicly=True)
        there = _video_user(other, token, 'Second Nick', account.email, show_publicly=True)
        sync_video_user_with_account_profile(here, account)
        here.refresh_from_db()
        here.profile = {'display_name': 'Stage Name', 'contact_email': account.email}
        here.save(update_fields=['profile'])

        sent = []

        class RecordingLayer:
            async def group_send(self, group, message):
                sent.append((group, message))

        with patch(
            'eventyay.base.services.user.get_channel_layer',
            return_value=RecordingLayer(),
        ):
            with django_capture_on_commit_callbacks(execute=False) as callbacks:
                publish_video_public_profile(here)
            for callback in callbacks:
                if getattr(callback, 'persona_profile_refresh', False):
                    callback()

        there.refresh_from_db()
        sibling_messages = [
            message
            for group, message in sent
            if group == GROUP_USER.format(id=there.pk)
        ]
        assert sibling_messages
        assert sibling_messages[0]['event_type'] == 'user.updated'
        assert sibling_messages[0]['data']['id'] == str(there.pk)
        assert sibling_messages[0]['data']['profile']['display_name'] == 'Stage Name'
        assert there.profile['display_name'] == 'Stage Name'


@pytest.mark.django_db
def test_profile_menu_plugin_links_follow_dropdown_order():
    def link(label, icon, href):
        def receiver(sender, **kwargs):
            return format_html(
                '<a class="dropdown-item" href="{}"><i class="fa {}"></i> {}</a>',
                href,
                icon,
                label,
            )

        return receiver

    def pair(sender, **kwargs):
        return (
            '<a class="dropdown-item" href="/common/alpha/"><i class="fa fa-link"></i> Alpha desk</a>'
            '<a class="dropdown-item" href="/common/beta/"><i class="fa fa-link"></i> Beta desk</a>'
        )

    receivers = (
        link('My shifts', 'fa-calendar-check-o', '/common/shifts/'),
        link('My exhibitions', 'fa-th-list', '/common/exhibitions/'),
        link('Skip me', 'fa-link', 'javascript:alert(1)'),
        pair,
    )
    for index, receiver in enumerate(receivers):
        user_dashboard_links.connect(receiver, dispatch_uid=f'test_video_menu_link_{index}')
    try:
        request = RequestFactory().get('/video/')
        request.user = AnonymousUser()
        links = profile_dropdown_plugin_links(request)
    finally:
        for index in range(len(receivers)):
            user_dashboard_links.disconnect(dispatch_uid=f'test_video_menu_link_{index}')

    assert [(item['label'], item['icon'], item['href']) for item in links] == [
        ('Alpha desk', 'fa-link', '/common/alpha/'),
        ('Beta desk', 'fa-link', '/common/beta/'),
        ('My exhibitions', 'fa-th-list', '/common/exhibitions/'),
        ('My shifts', 'fa-calendar-check-o', '/common/shifts/'),
    ]


@pytest.mark.django_db
def test_kiosk_visibility_persists_without_account_sync(event):
    kiosk = User.objects.create(
        event=event,
        type=User.UserType.KIOSK,
        token_id='kiosk-1',
        show_publicly=False,
        profile={'display_name': 'Hall Kiosk'},
    )

    kiosk.show_publicly = True
    publish_video_visibility(kiosk)
    kiosk.refresh_from_db()
    assert kiosk.show_publicly is True

    kiosk.show_publicly = False
    publish_video_visibility(kiosk)
    kiosk.refresh_from_db()
    assert kiosk.show_publicly is False


@pytest.mark.django_db
def test_visibility_updates_increment_profile_revision_and_strip_from_public_profile(
    event, django_capture_on_commit_callbacks
):
    with scopes_disabled():
        account = User.objects.create_user(
            email='revision-user@example.com',
            password=None,
            fullname='Revision User',
        )
    persona = _video_user(
        event,
        encode_email(account.email),
        'Stage One',
        account.email,
        show_publicly=False,
    )

    sent = []

    class FakeLayer:
        async def group_send(self, group, message):
            sent.append((group, message))

    with patch('eventyay.base.services.user.get_channel_layer', return_value=FakeLayer()):
        with django_capture_on_commit_callbacks(execute=False) as callbacks_one:
            persona.show_publicly = True
            publish_video_visibility(persona)
        with django_capture_on_commit_callbacks(execute=False) as callbacks_two:
            persona.show_publicly = False
            publish_video_visibility(persona)

        # Even if callbacks fire out of order, both read the latest committed state
        # and carry monotonic profile_revision numbers.
        for callback in callbacks_two:
            if getattr(callback, 'persona_profile_refresh', False):
                callback()
        for callback in callbacks_one:
            if getattr(callback, 'persona_profile_refresh', False):
                callback()

    account.refresh_from_db()
    assert 'video_profile_revision' not in public_profile(account.profile)
    assert account.profile['video_profile_revision'] == 2
    assert len(sent) == 2
    revisions = [msg['data']['profile_revision'] for _, msg in sent]
    assert revisions == [2, 1]
    assert all(msg['data']['show_publicly'] is False for _, msg in sent)

    # Join snapshot carries the latest profile_revision, so a delayed rev-1 payload is < rev-2.
    persona.refresh_from_db()
    snapshot = persona.serialize_public(include_personal_data=True)
    assert snapshot['profile_revision'] == 2
    assert revisions[1] < snapshot['profile_revision']


@pytest.mark.django_db
def test_update_user_rejects_non_string_display_name(event):
    persona = _video_user(
        event,
        encode_email('bad-name@example.com'),
        'Valid Name',
        'bad-name@example.com',
    )
    with pytest.raises(ConsumerException) as exc_info:
        update_user(
            event_id=event.id,
            id=persona.id,
            data={'profile': {'display_name': 12345}},
        )
    assert exc_info.value.code == 'user.profile.invalid'
    persona.refresh_from_db()
    assert persona.profile['display_name'] == 'Valid Name'


@pytest.mark.django_db
def test_sync_preserves_explicit_account_visibility_when_promoting_name(event):
    with scopes_disabled():
        account = User.objects.create_user(
            email='explicit-hide@example.com',
            password=None,
            fullname='Explicit Hide',
            profile={'video_show_publicly': False},
        )
    persona = _video_user(
        event,
        encode_email(account.email),
        'Legacy Public Name',
        account.email,
        show_publicly=True,
    )

    sync_video_user_with_account_profile(persona, account)
    persona.refresh_from_db()
    account.refresh_from_db()
    assert persona.show_publicly is False
    assert account.profile['video_show_publicly'] is False
    assert persona.profile['display_name'] == 'Legacy Public Name'
    assert account.profile['display_name'] == 'Legacy Public Name'


@pytest.mark.django_db
def test_anonymous_public_profile_is_masked_for_attendees(event):
    with scopes_disabled():
        account = User.objects.create_user(
            email='masked@example.com',
            password='x',
            fullname='Real Name',
        )
        save_account_public_profile(
            account,
            display_name='Stage Name',
            visibility=VISIBILITY_ANONYMOUS,
        )
        token = encode_email(account.email)
        persona = _video_user(event, token, 'Stage Name', account.email, show_publicly=True)
        sync_video_user_with_account_profile(persona, account)
        persona.refresh_from_db()
        masked = persona.serialize_public()
        assert masked['profile']['display_name'] == 'Anonymous attendee'
        assert 'Stage' not in str(masked['profile'])
        admin = persona.serialize_public(include_admin_info=True)
        assert admin['email'] == account.email


@pytest.mark.django_db
def test_save_account_public_profile_updates_linked_events(event, organizer):
    with scopes_disabled():
        account = User.objects.create_user(
            email='shared-mask@example.com',
            password='x',
            fullname='Shared Mask',
        )
        token = encode_email(account.email)
        first = _video_user(event, token, 'First', account.email, show_publicly=False)
        second_event = Event.objects.create(
            organizer=organizer,
            name='Other',
            slug='other',
            date_from=event.date_from,
            live=True,
            currency='EUR',
        )
        second = _video_user(second_event, token, 'First', account.email, show_publicly=False)
        save_account_public_profile(account, display_name='Unified', visibility=VISIBILITY_ANONYMOUS)
        first.refresh_from_db()
        second.refresh_from_db()
        assert first.profile['display_name'] == 'Unified'
        assert second.profile['display_name'] == 'Unified'
        assert first.show_publicly is True


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_public_profile_settings_uses_persona_identity_and_saves_visibility(
    authenticated_client, user, event
):
    from django.urls import reverse

    with scopes_disabled():
        user.fullname = 'Account Name'
        user.profile = {}
        user.save()
        token = encode_email(user.email)
        persona = _video_user(event, token, 'Stage Name', user.email, show_publicly=True)
    url = reverse('eventyay_common:account.public-profile')
    page = authenticated_client.get(url)
    assert page.status_code == 200
    html = page.content.decode()
    assert 'Stage Name' in html
    assert 'Account Name' not in html or 'value="Stage Name"' in html
    assert 'checked' in html

    invalid = authenticated_client.post(url, {'display_name': 'Stage Name', 'visibility': 'nope'})
    assert invalid.status_code == 200
    invalid_html = invalid.content.decode()
    assert 'error' in invalid_html.lower() or 'Select a valid choice' in invalid_html
    user.refresh_from_db()
    persona.refresh_from_db()
    assert user.profile.get('video_public_visibility') in (None, 'public')
    assert persona.profile['display_name'] == 'Stage Name'
    assert persona.show_publicly is True

    saved = authenticated_client.post(url, {'display_name': 'Stage Name', 'visibility': 'anonymous'})
    assert saved.status_code == 302
    user.refresh_from_db()
    persona.refresh_from_db()
    assert user.profile['video_public_visibility'] == 'anonymous'
    assert persona.profile['display_name'] == 'Stage Name'
    assert persona.show_publicly is True
    assert persona.serialize_public()['profile']['display_name'] == 'Anonymous attendee'


@pytest.mark.django_db
def test_anonymous_profile_is_masked_in_attendee_search_and_join_identity(event):
    with scopes_disabled():
        account = User.objects.create_user(
            email='search-mask@example.com',
            password='x',
            fullname='Search Mask',
        )
        token = encode_email(account.email)
        persona = _video_user(
            event,
            token,
            'Hidden Stage Name',
            account.email,
            show_publicly=True,
            avatar={'url': 'https://example.invalid/avatar.png'},
        )
        save_account_public_profile(
            account,
            display_name='Hidden Stage Name',
            visibility=VISIBILITY_ANONYMOUS,
        )
        persona.refresh_from_db()

        listed = search_users(event_id=event.id, page=1, page_size=20, search_term='')
        listed_profile = next(row['profile'] for row in listed['results'] if row['id'] == str(persona.id))
        assert listed_profile['display_name'] == 'Anonymous attendee'
        assert 'Hidden Stage Name' not in str(listed_profile)
        assert 'avatar.png' not in str(listed_profile)

        found = search_users(event_id=event.id, page=1, page_size=20, search_term='Hidden Stage Name')
        assert all(row['id'] != str(persona.id) for row in found['results'])

        admin_found = search_users(
            event_id=event.id,
            page=1,
            page_size=20,
            search_term='Hidden Stage Name',
            include_admin_info=True,
            include_private=True,
        )
        admin_profile = next(row['profile'] for row in admin_found['results'] if row['id'] == str(persona.id))
        assert admin_profile['display_name'] == 'Hidden Stage Name'

        identity = resolve_join_identity(persona)
        assert identity.anonymous is True
        assert identity.name == 'Anonymous attendee'
        assert identity.avatar_url == ''
        assert identity.email == ''


@pytest.mark.django_db
def test_legacy_visibility_toggle_updates_persona_visibility_enum(event):
    with scopes_disabled():
        account = User.objects.create_user(
            email='legacy-toggle@example.com',
            password='x',
            fullname='Legacy Toggle',
        )
        token = encode_email(account.email)
        persona = _video_user(event, token, 'Toggle Name', account.email, show_publicly=True)
        save_account_public_profile(account, display_name='Toggle Name', visibility=VISIBILITY_ANONYMOUS)
        persona.refresh_from_db()
        persona.show_publicly = False
        publish_video_visibility(persona)
        persona.show_publicly = True
        publish_video_visibility(persona)
        persona.refresh_from_db()
        account.refresh_from_db()
        assert account.profile['video_public_visibility'] == 'public'
        assert persona.profile['video_public_visibility'] == 'public'
        assert persona.serialize_public()['profile']['display_name'] == 'Toggle Name'


@pytest.mark.django_db
def test_first_account_profile_save_keeps_persona_avatar(event):
    with scopes_disabled():
        account = User.objects.create_user(
            email='avatar-keep@example.com',
            password='x',
            fullname='Avatar Keep',
        )
        account.profile = {}
        account.save(update_fields=['profile'])
        token = encode_email(account.email)
        avatar = {'url': 'https://example.invalid/kept.png'}
        persona = _video_user(event, token, 'Avatar Name', account.email, show_publicly=True, avatar=avatar)
        save_account_public_profile(account, display_name='Avatar Name', visibility='public')
        account.refresh_from_db()
        persona.refresh_from_db()
        assert account.profile['avatar'] == avatar
        assert persona.profile['avatar'] == avatar


@pytest.mark.django_db
def test_bulk_and_single_payloads_mask_anonymous_alike(event):
    with scopes_disabled():
        persona = User.objects.create(
            event=event,
            token_id='bulk-mask',
            show_publicly=True,
            pretalx_id='SPK1',
            profile={
                'display_name': 'Real Stage',
                'video_public_visibility': VISIBILITY_ANONYMOUS,
                'avatar': {'url': 'https://example.invalid/real.png'},
            },
        )
        single = persona.serialize_public()
        bulk = next(row for row in fetch_users(event.id, ids=[persona.id]) if str(row['id']) == str(persona.id))
        admin = next(
            row
            for row in fetch_users(event.id, ids=[persona.id], include_admin_info=True)
            if str(row['id']) == str(persona.id)
        )
    for payload in (single, bulk):
        assert payload['profile']['display_name'] == 'Anonymous attendee'
        assert payload['pretalx_id'] is None
        assert 'Real Stage' not in str(payload)
        assert 'real.png' not in str(payload)
    assert admin['profile']['display_name'] == 'Real Stage'
    assert admin['pretalx_id'] == 'SPK1'


@pytest.mark.django_db
def test_public_persona_without_visibility_key_is_found_by_name(event):
    with scopes_disabled():
        persona = _video_user(event, 'legacy-public', 'Findable Legacy', 'legacy-find@example.com', show_publicly=True)
        found = search_users(event_id=event.id, page=1, page_size=20, search_term='Findable')
    assert [row['id'] for row in found['results']] == [str(persona.id)]
    assert found['results'][0]['profile']['display_name'] == 'Findable Legacy'


@pytest.mark.django_db
def test_ticket_only_persona_accepts_the_visibility_enum(event):
    with scopes_disabled():
        persona = _video_user(event, 'ticket-only', 'Ticket Name', 'ticket-only@example.com')
        publish_video_visibility(persona, visibility=VISIBILITY_ANONYMOUS)
        persona.refresh_from_db()
    assert persona.profile['video_public_visibility'] == VISIBILITY_ANONYMOUS
    assert persona.show_publicly is True
    assert persona.serialize_public()['profile']['display_name'] == 'Anonymous attendee'


@pytest.mark.django_db
def test_cached_call_names_follow_a_later_visibility_change(event):
    with scopes_disabled():
        persona = _video_user(event, 'call-name', 'Hand Raiser', 'hand-raiser@example.com', show_publicly=True)
        assert read_display_names(event.id, [persona.id]) == {str(persona.id): 'Hand Raiser'}
        publish_video_visibility(persona, visibility=VISIBILITY_ANONYMOUS)
        assert read_display_names(event.id, [str(persona.id)]) == {str(persona.id): 'Anonymous attendee'}
        assert read_display_names(event.id, [persona.id], reveal=True) == {str(persona.id): 'Hand Raiser'}
        assert read_display_names(event.id, ['not-a-number']) == {}


@pytest.mark.django_db
def test_public_profile_change_is_announced_after_commit(event, django_capture_on_commit_callbacks):
    layer = MagicMock()
    layer.group_send = AsyncMock()
    with scopes_disabled():
        persona = _video_user(event, 'announce', 'Announced', 'announce@example.com', show_publicly=True)
        with patch('eventyay.base.services.user.get_channel_layer', return_value=layer):
            with django_capture_on_commit_callbacks() as callbacks:
                publish_video_visibility(persona, visibility=VISIBILITY_ANONYMOUS)
            layer.group_send.assert_not_called()
            for callback in callbacks:
                if callback.__qualname__.startswith('_schedule_public_profile_invalidation'):
                    callback()
    layer.group_send.assert_awaited_once_with(
        GROUP_EVENT.format(id=event.id),
        {'type': 'user.public_profile.changed', 'id': str(persona.id)},
    )


@pytest.mark.django_db
def test_zoom_meeting_uses_the_current_identity(event, user):
    with scopes_disabled():
        persona = _video_user(event, 'zoom-later', 'Zoom Name', 'zoom-later@example.com', show_publicly=True)
        publish_video_visibility(persona, visibility=VISIBILITY_ANONYMOUS)
    data = signing.dumps(
        {
            'mn': 11122233344,
            'pw': 'pass',
            'un': 'Zoom Name',
            'ho': False,
            'ui': str(persona.pk),
            'dc': True,
            'event_id': str(event.id),
            'client_id': '',
            'client_secret': '',
        }
    )
    request = RequestFactory().get(f'/zoom/meeting/?data={data}')
    request.user = user
    view = MeetingView()
    view.setup(request)
    ctx = view.get_context_data()
    assert ctx['user_name'] == 'Anonymous attendee'
    assert 'Zoom' not in ctx['zoom_web_url'].split('uname=')[1]


@pytest.mark.django_db
def test_anonymous_jitsi_token_carries_no_email_or_avatar(event):
    with scopes_disabled():
        persona = User.objects.create(
            event=event,
            token_id='jitsi-anon',
            email='jitsi-hidden@example.com',
            profile={
                'display_name': 'Hidden Caller',
                'video_public_visibility': VISIBILITY_ANONYMOUS,
                'avatar': {'url': 'https://example.invalid/caller.png'},
            },
        )
    module = JitsiModule(MagicMock(user=persona))
    module.module_config = {}
    secret = 'x' * 32
    token = module._build_jwt(
        SimpleNamespace(app_id='app', app_secret=secret, key_id=''),
        'meet.example.invalid',
        'room',
        resolve_join_identity(persona),
        '',
        False,
    )
    claims = jwt.decode(token, secret, algorithms=['HS256'], audience='jitsi')
    caller = claims['context']['user']
    assert caller['name'] == 'Anonymous attendee'
    assert caller['email'] == ''
    assert caller['avatar'] == ''
    assert 'Hidden Caller' not in str(claims)


@pytest.mark.django_db
def test_personal_payload_includes_visibility_and_ticket_only_refreshes_self(
    event, django_capture_on_commit_callbacks
):
    from eventyay.base.services.user import _notify_public_profile_rooms
    from eventyay.base.models.room import Room, RoomView

    layer = MagicMock()
    layer.group_send = AsyncMock()
    with scopes_disabled():
        persona = _video_user(event, 'ticket-self', 'Ticket Self', 'ticket-self@example.com', show_publicly=True)
        with patch('eventyay.base.services.user.get_channel_layer', return_value=layer):
            with django_capture_on_commit_callbacks() as callbacks:
                publish_video_visibility(persona, visibility=VISIBILITY_ANONYMOUS)
            for callback in callbacks:
                if callback.__qualname__.startswith(
                    ('_schedule_public_profile_invalidation', '_schedule_persona_refresh')
                ):
                    callback()
        persona.refresh_from_db()
        personal = persona.serialize_public(include_personal_data=True)
        assert personal['visibility'] == VISIBILITY_ANONYMOUS
        assert 'video_public_visibility' not in personal['profile']

    sent_types = [call.args[1]['type'] for call in layer.group_send.await_args_list]
    assert 'user.public_profile.changed' in sent_types
    assert 'user.broadcast' in sent_types

    # Verify _notify_public_profile_rooms attaches profile_revision for ordering.
    layer.group_send.reset_mock()
    with scopes_disabled():
        account = User.objects.create_user(email='rev-order@example.com', password='x', fullname='Rev Order')
        linked = _video_user(event, encode_email(account.email), 'Rev Order', account.email, show_publicly=True)
        save_account_public_profile(account, display_name='Rev Order', visibility=VISIBILITY_ANONYMOUS)
        room = Room.objects.create(event=event, name='Rev Room')
        RoomView.objects.create(room=room, user=linked)
        with patch('eventyay.base.services.user.get_channel_layer', return_value=layer):
            _notify_public_profile_rooms([linked.pk], {linked.pk: True})

    account.refresh_from_db()
    viewer_call = layer.group_send.await_args_list[0].args[1]
    assert viewer_call['type'] == 'room.viewer.added'
    assert viewer_call['profile_revision'] == account.profile['video_profile_revision']
    assert viewer_call['user']['profile']['display_name'] == 'Anonymous attendee'


@pytest.mark.django_db
def test_chat_history_masks_historical_channel_member_events(event, monkeypatch):
    from asgiref.sync import async_to_sync
    from channels import db as channels_db
    from eventyay.base.models.chat import Channel, ChatEvent
    from eventyay.base.models.room import Room
    from eventyay.base.services.chat import ChatService

    monkeypatch.setattr(channels_db, 'close_old_connections', lambda: None)
    with scopes_disabled():
        room = Room.objects.create(event=event, name='History Room')
        channel = Channel.objects.create(event=event, room=room)
        persona = _video_user(event, 'chat-hist', 'Old Real Name', 'chat-hist@example.com', show_publicly=True)
        ChatEvent.objects.create(
            id=1,
            channel=channel,
            event_type='channel.member',
            sender=persona,
            content={'membership': 'join', 'user': persona.serialize_public()},
        )
        publish_video_visibility(persona, visibility=VISIBILITY_ANONYMOUS)
        service = ChatService(event)
        events, _ = async_to_sync(service.get_events)(
            channel, before_id=10, users_known_to_client={str(persona.id)}
        )
        admin_events, _ = async_to_sync(service.get_events)(
            channel, before_id=10, users_known_to_client={str(persona.id)}, include_admin_info=True
        )

    assert events[0]['content']['user']['profile']['display_name'] == 'Anonymous attendee'
    assert 'Old Real Name' not in str(events[0])
    assert admin_events[0]['content']['user']['profile']['display_name'] == 'Old Real Name'


@pytest.mark.django_db
def test_starred_sharing_toggle_syncs_account_visibility_and_personas(authenticated_client, user, event):
    import json
    from django.urls import reverse

    with scopes_disabled():
        event.talks_published = True
        event.feature_flags.update({'show_schedule': True})
        event.save(update_fields=['talks_published', 'feature_flags'])
        event.release_schedule('v1')
        user.profile = {'display_name': 'Star User', 'video_public_visibility': 'private', 'video_show_publicly': False}
        user.show_publicly = False
        user.save(update_fields=['profile', 'show_publicly'])
        persona = _video_user(event, encode_email(user.email), 'Star User', user.email, show_publicly=False)

    url = reverse(
        'agenda:starred-sharing',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    response = authenticated_client.post(url, data=json.dumps({'show_publicly': True}), content_type='application/json')
    assert response.status_code == 200
    user.refresh_from_db()
    persona.refresh_from_db()
    assert user.show_publicly is True
    assert user.profile['video_public_visibility'] == 'public'
    assert persona.show_publicly is True
    assert persona.profile['video_public_visibility'] == 'public'


@pytest.mark.django_db
def test_set_account_show_publicly_false_preserves_anonymous(event):
    with scopes_disabled():
        account = User.objects.create_user(
            email='anon-stars@example.com',
            password='x',
            fullname='Anon Stars',
            show_publicly=True,
            profile={
                'display_name': 'Anon Stars',
                'video_public_visibility': VISIBILITY_ANONYMOUS,
                'video_show_publicly': True,
            },
        )
        persona = _video_user(
            event,
            encode_email(account.email),
            'Anon Stars',
            account.email,
            show_publicly=True,
        )
        persona.profile = {
            **(persona.profile or {}),
            'video_public_visibility': VISIBILITY_ANONYMOUS,
        }
        persona.save(update_fields=['profile'])

        set_account_show_publicly(account, False)

        account.refresh_from_db()
        persona.refresh_from_db()
        assert account.show_publicly is False
        assert account.profile['video_public_visibility'] == VISIBILITY_ANONYMOUS
        assert persona.show_publicly is False
        assert persona.profile['video_public_visibility'] == VISIBILITY_ANONYMOUS


@pytest.mark.django_db
def test_account_public_profile_defaults_uses_legacy_show_publicly_without_persona():
    with scopes_disabled():
        account = User.objects.create_user(
            email='legacy-public@example.com',
            password='x',
            fullname='Legacy Public',
            show_publicly=True,
            profile={},
        )
        name, visibility = account_public_profile_defaults(account)
        assert name == 'Legacy Public'
        assert visibility == VISIBILITY_PUBLIC

        account.show_publicly = False
        account.save(update_fields=['show_publicly'])
        _, private_visibility = account_public_profile_defaults(account)
        assert private_visibility == VISIBILITY_PRIVATE


@pytest.mark.django_db
def test_publish_video_visibility_updates_cached_profile_revision(event):
    with scopes_disabled():
        account = User.objects.create_user(
            email='rev-cache@example.com',
            password='x',
            fullname='Rev Cache',
            profile={'display_name': 'Rev Cache', 'video_profile_revision': 3},
        )
        persona = _video_user(
            event,
            encode_email(account.email),
            'Rev Cache',
            account.email,
            show_publicly=False,
        )
        persona._account_profile_revision = 3
        persona.show_publicly = True

        publish_video_visibility(persona)

        assert persona._account_profile_revision == 4


@pytest.mark.django_db
def test_publish_video_public_profile_drops_missing_managed_avatar(event):
    with scopes_disabled():
        account = User.objects.create_user(
            email='missing-avatar@example.com',
            password='x',
            fullname='Missing Avatar',
        )
        persona = _video_user(
            event,
            encode_email(account.email),
            'Missing Avatar',
            account.email,
            show_publicly=True,
        )
        missing_url = f'/media/public_profiles/user_{account.pk}/gone.png'
        persona.profile = {
            **(persona.profile or {}),
            'display_name': 'Missing Avatar',
            'avatar': {'url': missing_url},
        }
        persona.save(update_fields=['profile'])

        with patch('eventyay.base.services.user.default_storage.exists', return_value=False), patch(
            'eventyay.base.services.user.public_avatar_path_for_url',
            return_value=f'public_profiles/user_{account.pk}/gone.png',
        ):
            publish_video_public_profile(persona)

        account.refresh_from_db()
        persona.refresh_from_db()
        assert account.profile.get('avatar') is None
        assert persona.profile.get('avatar') is None


def test_set_publicly_visible_rejects_non_string_visibility():
    from asgiref.sync import async_to_sync
    from eventyay.features.live.modules.auth import AuthModule

    consumer = MagicMock()
    consumer.user = MagicMock()
    consumer.event.has_permission_async = AsyncMock(return_value=True)
    consumer.send_error = AsyncMock()
    module = AuthModule(consumer)

    for bad_visibility in ([], {}, 123, True):
        consumer.send_error.reset_mock()
        async_to_sync(module.set_publicly_visible)({'visibility': bad_visibility})
        consumer.send_error.assert_awaited_once_with(code='user.set_publicly_visible.invalid')



