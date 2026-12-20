import datetime as dt
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from asgiref.sync import async_to_sync
from django.apps import apps
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled
from freezegun import freeze_time

from eventyay.base.meetup import EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE
from eventyay.base.models import Announcement, Event, LogEntry, Team, User
from eventyay.base.services.announcement import (
    broadcast_announcement,
    get_announcements,
    is_announcements_enabled_fresh,
    update_announcement,
)
from eventyay.base.services.event import _config_serializer, get_event_config_for_user
from eventyay.eventyay_common.views.announcements import sorted_announcements
from eventyay.features.live.modules.announcement import AnnouncementModule
from eventyay.features.live.modules.auth import AuthModule


BROADCAST = 'eventyay.eventyay_common.views.announcements.broadcast_announcement'


@pytest.fixture(autouse=True)
def site_url(settings):
    # The control middleware redirects requests for other hosts to SITE_URL.
    settings.SITE_URL = 'https://testserver'


def url(event, name, **kwargs):
    return reverse(
        f'eventyay_common:{name}',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, **kwargs},
    )


@pytest.fixture
def enabled_event(event):
    event.settings.announcements_enabled = True
    return event


@pytest.fixture
def draft(enabled_event):
    return Announcement.objects.create(event=enabled_event, text='Keynote moves to Hall B')


def log_types(event):
    with scopes_disabled():
        return list(
            LogEntry.objects.filter(event=event, action_type__startswith='eventyay.event.announcement.').values_list(
                'action_type', flat=True
            )
        )


@pytest.mark.django_db
def test_setting_is_off_by_default_and_hides_everything(organizer_client, event):
    assert event.settings.announcements_enabled is False

    response = organizer_client.get(url(event, 'event.live'))
    assert response.status_code == 200
    assert url(event, 'event.announcements') not in response.content.decode()

    assert organizer_client.get(url(event, 'event.announcements')).status_code == 404
    assert organizer_client.get(url(event, 'event.announcements.add')).status_code == 404


@pytest.mark.django_db
def test_settings_display_tab_has_the_checkbox(organizer_client, event):
    response = organizer_client.get(url(event, 'event.update'))
    assert response.status_code == 200
    content = response.content.decode()
    assert 'name="settings-announcements_enabled"' in content
    assert 'Enable announcements' in content


@pytest.mark.django_db
def test_enabled_setting_shows_nav_item_and_list(organizer_client, enabled_event, draft):
    response = organizer_client.get(url(enabled_event, 'event.live'))
    assert url(enabled_event, 'event.announcements') in response.content.decode()

    response = organizer_client.get(url(enabled_event, 'event.announcements'))
    assert response.status_code == 200
    assert 'Keynote moves to Hall B' in response.content.decode()


@pytest.mark.django_db
def test_user_without_settings_permission_gets_403(client, organizer, enabled_event):
    other = User.objects.create_user(email='viewer@example.com', password='pw')
    team = Team.objects.create(organizer=organizer, name='Viewers', all_events=True, can_view_orders=True)
    team.members.add(other)
    client.force_login(other)

    assert client.get(url(enabled_event, 'event.announcements')).status_code == 403


@pytest.mark.django_db
def test_create_saves_a_draft_and_logs(organizer_client, enabled_event):
    with patch(BROADCAST) as broadcast:
        response = organizer_client.post(
            url(enabled_event, 'event.announcements.add'),
            {'text': 'Lunch is in Hall B', 'show_until': ''},
        )
    announcement = enabled_event.announcements.get()
    assert response.status_code == 302
    assert response['Location'] == url(enabled_event, 'event.announcements.edit', announcement=announcement.pk)
    assert announcement.state == Announcement.States.DRAFT
    assert announcement.show_until is None
    assert log_types(enabled_event) == ['eventyay.event.announcement.added']
    broadcast.assert_not_called()


@pytest.mark.django_db
def test_show_until_uses_the_event_timezone(organizer_client, enabled_event):
    enabled_event.settings.timezone = 'Asia/Kolkata'
    organizer_client.post(
        url(enabled_event, 'event.announcements.add'),
        {'text': 'Doors open', 'show_until': '2030-01-01T10:00'},
    )
    announcement = enabled_event.announcements.get()
    assert announcement.show_until == dt.datetime(2030, 1, 1, 10, 0, tzinfo=ZoneInfo('Asia/Kolkata'))


@pytest.mark.django_db
def test_draft_can_be_edited(organizer_client, enabled_event, draft):
    organizer_client.post(
        url(enabled_event, 'event.announcements.edit', announcement=draft.pk),
        {'text': 'Keynote moves to Hall C', 'show_until': ''},
    )
    draft.refresh_from_db()
    assert draft.text == 'Keynote moves to Hall C'
    assert log_types(enabled_event) == ['eventyay.event.announcement.changed']


@pytest.mark.django_db
def test_activate_then_archive_broadcasts_each_change(organizer_client, enabled_event, draft):
    state_url = url(enabled_event, 'event.announcements.state', announcement=draft.pk)

    with patch(BROADCAST) as broadcast:
        organizer_client.post(state_url, {'state': 'active'})
        draft.refresh_from_db()
        assert draft.state == Announcement.States.ACTIVE
        assert broadcast.call_count == 1

        organizer_client.post(state_url, {'state': 'archived'})
        draft.refresh_from_db()
        assert draft.state == Announcement.States.ARCHIVED
        assert broadcast.call_count == 2

        # Archived is final, the video admin did not allow going back either.
        organizer_client.post(state_url, {'state': 'active'})
        draft.refresh_from_db()
        assert draft.state == Announcement.States.ARCHIVED
        assert broadcast.call_count == 2

    assert sorted(log_types(enabled_event)) == [
        'eventyay.event.announcement.activated',
        'eventyay.event.announcement.archived',
    ]


@pytest.mark.django_db
def test_state_change_rejects_unknown_state_and_get(organizer_client, enabled_event, draft):
    state_url = url(enabled_event, 'event.announcements.state', announcement=draft.pk)
    with patch(BROADCAST) as broadcast:
        organizer_client.post(state_url, {'state': 'draft'})
        assert organizer_client.get(state_url).status_code == 405
    draft.refresh_from_db()
    assert draft.state == Announcement.States.DRAFT
    broadcast.assert_not_called()


@pytest.mark.django_db
def test_edit_page_shows_list_and_panel_in_old_order(organizer_client, enabled_event, draft):
    archived = Announcement.objects.create(event=enabled_event, text='Old', state=Announcement.States.ARCHIVED)
    expired = Announcement.objects.create(
        event=enabled_event, text='Gone', state=Announcement.States.ACTIVE, show_until=now() - dt.timedelta(hours=1)
    )
    active = Announcement.objects.create(event=enabled_event, text='Live', state=Announcement.States.ACTIVE)

    response = organizer_client.get(url(enabled_event, 'event.announcements.edit', announcement=draft.pk))
    assert response.status_code == 200
    assert [a.pk for a in response.context['announcements']] == [draft.pk, active.pk, expired.pk, archived.pk]
    content = response.content.decode()
    assert 'id="btn-progress-state"' in content
    assert 'data-show-until-minutes="10"' in content
    for state in ('draft', 'active', 'expired', 'archived'):
        assert f'<span class="announcement-badge {state}">{state}</span>' in content


@pytest.mark.django_db
def test_active_announcement_cannot_be_edited(organizer_client, enabled_event, draft):
    draft.state = Announcement.States.ACTIVE
    draft.save()
    organizer_client.post(
        url(enabled_event, 'event.announcements.edit', announcement=draft.pk),
        {'text': 'Changed after going live', 'show_until': ''},
    )
    draft.refresh_from_db()
    assert draft.text == 'Keynote moves to Hall B'


@pytest.mark.django_db
def test_clone_prefills_the_form(organizer_client, enabled_event, draft):
    response = organizer_client.get(url(enabled_event, 'event.announcements.add') + f'?clone={draft.pk}')
    assert response.status_code == 200
    assert response.context['form'].initial['text'] == 'Keynote moves to Hall B'


@pytest.mark.django_db
def test_announcement_of_another_event_is_404(organizer_client, enabled_event, organizer):
    other_event = Event.objects.create(
        organizer=organizer,
        name='Other',
        slug='other',
        date_from=enabled_event.date_from,
        currency='USD',
    )
    foreign = Announcement.objects.create(event=other_event, text='Not yours')
    foreign_url = url(enabled_event, 'event.announcements.edit', announcement=foreign.pk)
    assert organizer_client.get(foreign_url).status_code == 404
    base = url(enabled_event, 'event.announcements')
    for path in ('not-a-uuid/', 'add/'):
        assert organizer_client.get(base + path).status_code == 404
    assert organizer_client.get(url(enabled_event, 'event.announcements.add') + '?clone=not-a-uuid').status_code == 404


@pytest.mark.django_db
def test_broadcast_sends_to_the_event_group_after_commit(enabled_event, draft, django_capture_on_commit_callbacks):
    layer = MagicMock()
    layer.group_send = AsyncMock()
    with patch('eventyay.base.services.announcement.get_channel_layer', return_value=layer):
        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            broadcast_announcement(draft)
        layer.group_send.assert_not_awaited()
        for callback in callbacks:
            callback()

    group, message = layer.group_send.await_args.args
    assert group == f'event.{enabled_event.pk}'
    assert message['type'] == 'announcement.created_or_updated'
    assert message['announcement']['id'] == str(draft.pk)
    assert 'is_visible' not in message['announcement']


@pytest.mark.django_db
def test_video_config_follows_the_event_setting(event):
    event.config = {'live_features': {'announcements': True, 'chat_rooms': True}}
    event.save()
    with scope(event=event):
        assert _config_serializer(event).data['live_features']['announcements'] is False
        event.settings.announcements_enabled = True
        assert _config_serializer(event).data['live_features']['announcements'] is True


@pytest.mark.django_db
def test_migration_copies_the_video_flag_to_the_event_setting(organizer, event):
    migration = importlib.import_module('eventyay.base.migrations.0114_announcements_enabled_setting')
    Event_SettingsStore = apps.get_model('base', 'Event_SettingsStore')
    disabled = Event.objects.create(
        organizer=organizer,
        name='Disabled',
        slug='disabled',
        date_from=event.date_from,
        currency='USD',
        config={'live_features': {'announcements': False, 'kiosks': True}},
    )
    event.config = {'live_features': {'announcements': True, 'chat_rooms': True}}
    event.save()

    migration.copy_flag_to_settings(apps, None)
    event.refresh_from_db()
    disabled.refresh_from_db()
    # The old key stays for websocket workers that still run the old code during an upgrade.
    assert event.config == {'live_features': {'announcements': True, 'chat_rooms': True}}
    assert disabled.config == {'live_features': {'announcements': False, 'kiosks': True}}
    stored = Event_SettingsStore.objects.filter(key='announcements_enabled')
    assert list(stored.values_list('object_id', 'value')) == [(event.pk, 'True')]

    migration.move_flag_back_to_config(apps, None)
    event.refresh_from_db()
    assert event.config == {'live_features': {'chat_rooms': True, 'announcements': True}}
    assert not stored.exists()


@pytest.mark.django_db
def test_migration_keeps_existing_events_enabled_and_new_events_off(
    organizer, event, django_capture_on_commit_callbacks
):
    migration = importlib.import_module('eventyay.base.migrations.0114_announcements_enabled_setting')
    fresh = Event.objects.create(
        organizer=organizer, name='Fresh', slug='fresh', date_from=event.date_from, currency='USD'
    )
    event.config = {'live_features': {'announcements': True}}
    event.save()
    # Read both once so the old values are cached, as on a running server.
    assert is_announcements_enabled_fresh(event) is False
    assert is_announcements_enabled_fresh(fresh) is False

    with django_capture_on_commit_callbacks(execute=True):
        migration.copy_flag_to_settings(apps, None)

    assert is_announcements_enabled_fresh(event) is True
    assert is_announcements_enabled_fresh(fresh) is False


@pytest.mark.django_db
def test_migration_keeps_truthy_values_and_restores_explicit_false(organizer, event):
    migration = importlib.import_module('eventyay.base.migrations.0114_announcements_enabled_setting')
    Event_SettingsStore = apps.get_model('base', 'Event_SettingsStore')
    event.config = {'live_features': {'announcements': 1}}
    event.save()

    migration.copy_flag_to_settings(apps, None)
    assert Event_SettingsStore.objects.get(object_id=event.pk, key='announcements_enabled').value == 'True'

    # Turned off from Home while an old client left a stale True in the config.
    Event_SettingsStore.objects.filter(object_id=event.pk, key='announcements_enabled').update(value='False')
    event.refresh_from_db()
    event.config = {'live_features': {'announcements': True}}
    event.save()

    migration.move_flag_back_to_config(apps, None)
    event.refresh_from_db()
    assert event.config == {'live_features': {'announcements': False}}


@pytest.mark.django_db
def test_broadcast_failure_after_commit_is_logged(enabled_event, draft, django_capture_on_commit_callbacks, caplog):
    layer = MagicMock()
    layer.group_send = AsyncMock(side_effect=ConnectionError('channel layer down'))
    with patch('eventyay.base.services.announcement.get_channel_layer', return_value=layer):
        with django_capture_on_commit_callbacks(execute=True):
            broadcast_announcement(draft)
    assert 'Could not send announcement.created_or_updated' in caplog.text


@pytest.mark.django_db
def test_enabling_from_home_tells_connected_video_clients(organizer_client, event):
    # Same minimal form data as tests/stable/test_publication.py
    data = {
        'name_0': 'Test Event',
        'slug': event.slug,
        'date_from_0': '2026-10-01',
        'date_from_1': '10:00:00',
        'date_to_0': '2026-10-02',
        'date_to_1': '18:00:00',
        'email': event.email,
        'settings-timezone': 'UTC',
        'settings-locale': 'en',
        'settings-locales': ['en'],
        'settings-announcements_enabled': 'on',
        'header-links-TOTAL_FORMS': '0',
        'header-links-INITIAL_FORMS': '0',
        'header-links-MIN_NUM_FORMS': '0',
        'header-links-MAX_NUM_FORMS': '1000',
        'footer-links-TOTAL_FORMS': '0',
        'footer-links-INITIAL_FORMS': '0',
        'footer-links-MIN_NUM_FORMS': '0',
        'footer-links-MAX_NUM_FORMS': '1000',
    }
    with patch('eventyay.eventyay_common.views.event.send_to_event_after_commit') as send:
        response = organizer_client.post(url(event, 'event.update'), data)
    assert response.status_code == 302
    send.assert_called_once_with(event.pk, {'type': 'event.update'})
    event.settings.flush()
    assert event.settings.announcements_enabled is True


@pytest.mark.django_db
def test_fresh_read_sees_a_change_made_on_another_instance(event):
    consumer_event = Event.objects.get(pk=event.pk)
    assert is_announcements_enabled_fresh(consumer_event) is False
    assert consumer_event.settings.announcements_enabled is False  # now cached on this instance

    Event.objects.get(pk=event.pk).settings.announcements_enabled = True

    assert consumer_event.settings.announcements_enabled is False
    assert is_announcements_enabled_fresh(consumer_event) is True


@pytest.mark.django_db
def test_meetup_navigation_has_the_announcements_item(organizer_client, enabled_event):
    enabled_event.settings.set(EVENT_TYPE_SETTING, MEETUP_EVENT_TYPE)
    response = organizer_client.get(url(enabled_event, 'event.update'))
    assert response.status_code == 200
    assert 'Meetup settings' in response.content.decode()
    assert url(enabled_event, 'event.announcements') in response.content.decode()


@pytest.mark.django_db
def test_video_moderators_can_manage_announcements(client, organizer, enabled_event):
    moderator = User.objects.create_user(email='moderator@example.com', password='pw')
    team = Team.objects.create(organizer=organizer, name='Moderators', all_events=True, can_video_moderate=True)
    team.members.add(moderator)
    client.force_login(moderator)

    response = client.get(url(enabled_event, 'event.announcements'))
    assert response.status_code == 200
    assert url(enabled_event, 'event.announcements') in response.content.decode()


@pytest.mark.django_db
def test_sorting_works_on_leap_day(enabled_event, draft):
    with freeze_time('2028-02-29 12:00:00'):
        later = Announcement.objects.create(
            event=enabled_event, text='Until 1pm', show_until=now() + dt.timedelta(hours=1)
        )
        assert sorted_announcements(enabled_event) == [later, draft]


@pytest.mark.django_db
def test_activating_an_already_expired_draft_is_not_broadcast(organizer_client, enabled_event, draft):
    draft.show_until = now() - dt.timedelta(hours=1)
    draft.save()
    with patch(BROADCAST) as broadcast:
        state_url = url(enabled_event, 'event.announcements.state', announcement=draft.pk)
        organizer_client.post(state_url, {'state': 'active'})
    draft.refresh_from_db()
    assert draft.state == Announcement.States.ACTIVE
    broadcast.assert_not_called()


@pytest.mark.django_db
def test_migration_clears_cached_settings_after_commit_and_handles_null_live_features(
    event, django_capture_on_commit_callbacks
):
    migration = importlib.import_module('eventyay.base.migrations.0114_announcements_enabled_setting')
    event.config = {'live_features': {'announcements': True}}
    event.save()

    with patch.object(migration, 'cache') as cache:
        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            migration.copy_flag_to_settings(apps, None)
        # Not before the migration commits, or a request in between could cache the old settings again.
        cache.delete.assert_not_called()
        for callback in callbacks:
            callback()
        cache.delete.assert_called_once_with(f'hierarkey_event_{event.pk}')

        event.refresh_from_db()
        event.config = {'live_features': None}
        event.save()
        cache.delete.reset_mock()
        with django_capture_on_commit_callbacks(execute=True):
            migration.move_flag_back_to_config(apps, None)
        cache.delete.assert_called_once_with(f'hierarkey_event_{event.pk}')

    event.refresh_from_db()
    assert event.config == {'live_features': {'announcements': True}}


@pytest.mark.asyncio
async def test_push_announce_does_not_query_per_client():
    consumer = MagicMock()
    consumer.send_json = AsyncMock()
    module = AnnouncementModule(consumer)
    with patch('eventyay.features.live.modules.announcement.announcements_enabled_async') as enabled:
        await module.push_announce({'announcement': {'id': '1', 'text': 'Hi'}})
    enabled.assert_not_called()
    consumer.send_json.assert_awaited_once_with(['announcement.created_or_updated', {'id': '1', 'text': 'Hi'}])


@pytest.mark.django_db
def test_websocket_update_reports_visibility_read_under_the_lock(enabled_event, draft):
    draft.state = Announcement.States.ACTIVE
    draft.save()
    # .func is the sync function behind database_sync_to_async, so it runs in the test transaction.
    was_visible, result = update_announcement.func(id=draft.pk, event=enabled_event.pk, state='archived')
    assert was_visible is True
    assert result['state'] == 'archived'
    assert result['is_visible'] is False


@pytest.mark.asyncio
async def test_websocket_archive_of_a_visible_announcement_is_broadcast():
    consumer = MagicMock()
    consumer.user = MagicMock()
    consumer.event.id = 1
    consumer.event.has_permission_async = AsyncMock(return_value=True)
    consumer.send_success = AsyncMock()
    consumer.channel_layer.group_send = AsyncMock()
    module = AnnouncementModule(consumer)
    archived = {'id': '1', 'text': 'Hi', 'show_until': None, 'state': 'archived', 'is_visible': False}
    with (
        patch('eventyay.features.live.modules.announcement.announcements_enabled_async', AsyncMock(return_value=True)),
        patch(
            'eventyay.features.live.modules.announcement.update_announcement',
            AsyncMock(return_value=(True, archived)),
        ),
    ):
        await module.update_announcement({'id': '1', 'state': 'archived'})
    consumer.channel_layer.group_send.assert_awaited_once()


@pytest.mark.django_db
@pytest.mark.parametrize(
    'offset, expected_utc',
    [
        ('120', dt.datetime(2027, 10, 31, 0, 20, tzinfo=dt.UTC)),  # first 02:20, still summer time
        ('60', dt.datetime(2027, 10, 31, 1, 20, tzinfo=dt.UTC)),  # second 02:20, winter time
    ],
)
def test_quick_button_offset_saves_a_time_in_the_repeated_hour(organizer_client, enabled_event, offset, expected_utc):
    enabled_event.settings.timezone = 'Europe/Berlin'
    organizer_client.post(
        url(enabled_event, 'event.announcements.add'),
        {'text': 'Clocks go back', 'show_until': '2027-10-31T02:20', 'show_until_offset': offset},
    )
    assert enabled_event.announcements.get().show_until == expected_utc


@pytest.mark.django_db
@pytest.mark.parametrize('offset', ['', '0', 'abc'])
def test_repeated_hour_without_a_matching_offset_is_rejected(organizer_client, enabled_event, offset):
    enabled_event.settings.timezone = 'Europe/Berlin'
    response = organizer_client.post(
        url(enabled_event, 'event.announcements.add'),
        {'text': 'Clocks go back', 'show_until': '2027-10-31T02:20', 'show_until_offset': offset},
    )
    assert response.status_code == 200
    assert response.context['form'].errors['show_until']
    assert not enabled_event.announcements.exists()


@pytest.mark.django_db
def test_edit_page_keeps_the_offset_of_a_saved_time(organizer_client, enabled_event, draft):
    enabled_event.settings.timezone = 'Europe/Berlin'
    draft.show_until = dt.datetime(2027, 10, 31, 1, 20, tzinfo=dt.UTC)  # second 02:20 in Berlin
    draft.save()
    edit_url = url(enabled_event, 'event.announcements.edit', announcement=draft.pk)
    content = organizer_client.get(edit_url).content.decode()
    assert 'value="2027-10-31T02:20"' in content
    assert 'name="show_until_offset" value="60"' in content


@pytest.mark.django_db
def test_offset_past_the_end_of_the_date_range_falls_back_to_event_time(organizer_client, enabled_event):
    # With offset -60 the instant would be in year 10000, which Python cannot represent.
    enabled_event.settings.timezone = 'UTC'
    response = organizer_client.post(
        url(enabled_event, 'event.announcements.add'),
        {'text': 'Far future', 'show_until': '9999-12-31T23:59', 'show_until_offset': '-60'},
    )
    assert response.status_code == 302
    assert enabled_event.announcements.get().show_until == dt.datetime(9999, 12, 31, 23, 59, tzinfo=dt.UTC)


@pytest.mark.django_db
def test_text_edit_keeps_the_seconds_of_the_stored_expiry(organizer_client, enabled_event, draft):
    enabled_event.settings.timezone = 'Europe/Berlin'
    stored = dt.datetime(2030, 1, 1, 11, 0, 45, tzinfo=dt.UTC)
    draft.show_until = stored
    draft.save()
    edit_url = url(enabled_event, 'event.announcements.edit', announcement=draft.pk)
    form = organizer_client.get(edit_url).context['form']
    shown = {'show_until': form['show_until'].value().strftime('%Y-%m-%dT%H:%M')}
    shown['show_until_offset'] = form.show_until_offset_value()

    organizer_client.post(edit_url, {'text': 'New text', **shown})
    draft.refresh_from_db()
    assert draft.text == 'New text'
    assert draft.show_until == stored

    organizer_client.post(edit_url, {'text': 'New text', 'show_until': '2030-01-01T12:05', 'show_until_offset': ''})
    draft.refresh_from_db()
    assert draft.show_until == dt.datetime(2030, 1, 1, 11, 5, tzinfo=dt.UTC)


@pytest.mark.django_db
def test_clone_keeps_the_seconds_of_the_source_expiry(organizer_client, enabled_event, draft):
    enabled_event.settings.timezone = 'Europe/Berlin'
    stored = dt.datetime(2030, 1, 1, 11, 0, 45, tzinfo=dt.UTC)
    draft.show_until = stored
    draft.save()
    clone_url = url(enabled_event, 'event.announcements.add') + f'?clone={draft.pk}'
    form = organizer_client.get(clone_url).context['form']
    shown = {'show_until': form['show_until'].value().strftime('%Y-%m-%dT%H:%M')}
    shown['show_until_offset'] = form.show_until_offset_value()

    response = organizer_client.post(clone_url, {'text': 'Keynote moves to Hall B', **shown})
    assert response.status_code == 302
    clone = enabled_event.announcements.exclude(pk=draft.pk).get()
    assert clone.show_until == stored

    changed = organizer_client.post(
        clone_url,
        {'text': 'Changed time', 'show_until': '2030-01-01T12:05', 'show_until_offset': ''},
    )
    assert changed.status_code == 302
    updated = enabled_event.announcements.exclude(pk=draft.pk).exclude(pk=clone.pk).get()
    assert updated.show_until == dt.datetime(2030, 1, 1, 11, 5, tzinfo=dt.UTC)


@pytest.mark.django_db
def test_page_renders_when_the_local_expiry_is_out_of_range(organizer_client, enabled_event, draft):
    # In Berlin this instant is in year 10000, which Python cannot represent.
    enabled_event.settings.timezone = 'Europe/Berlin'
    stored = dt.datetime(9999, 12, 31, 23, 59, tzinfo=dt.UTC)
    draft.show_until = stored
    draft.save()
    edit_url = url(enabled_event, 'event.announcements.edit', announcement=draft.pk)

    assert organizer_client.get(url(enabled_event, 'event.announcements')).status_code == 200
    response = organizer_client.get(edit_url)
    assert response.status_code == 200
    assert 'value="9999-12-31T23:59"' in response.content.decode()
    clone_url = url(enabled_event, 'event.announcements.add') + f'?clone={draft.pk}'
    assert organizer_client.get(clone_url).status_code == 200

    organizer_client.post(edit_url, {'text': 'New text', 'show_until': '9999-12-31T23:59', 'show_until_offset': ''})
    draft.refresh_from_db()
    assert draft.text == 'New text'
    assert draft.show_until == stored


@pytest.mark.django_db
@pytest.mark.parametrize('enabled', [True, False])
def test_login_payload_follows_the_setting_not_the_legacy_flag(event, enabled):
    event.config = {'live_features': {'announcements': not enabled}}
    event.save()
    event.settings.announcements_enabled = enabled
    active = Announcement.objects.create(event=event, text='Live', state=Announcement.States.ACTIVE)
    with scope(event=event):
        event_config = get_event_config_for_user(event, User.objects.create_user(email='a@example.com', password='pw'))
    result = SimpleNamespace(
        user=MagicMock(),
        view=None,
        event_config=event_config,
        chat_channels=[],
        chat_notification_counts={},
    )

    consumer = MagicMock()
    consumer.event = event
    consumer.scope = {'query_string': b''}
    consumer.send_json = AsyncMock()
    consumer.channel_layer.group_add = AsyncMock()
    redis = MagicMock()
    redis.return_value.__aenter__ = AsyncMock(return_value=MagicMock(hgetall=AsyncMock(return_value={})))
    redis.return_value.__aexit__ = AsyncMock(return_value=False)
    auth = 'eventyay.features.live.modules.auth'
    with (
        patch(f'{auth}.login', return_value=result),
        patch(f'{auth}.get_announcements', AsyncMock(return_value=get_announcements.func(event=event.pk))),
        patch(f'{auth}.aredis', redis),
        patch(f'{auth}.register_user_connection', AsyncMock()),
        patch(f'{auth}.ChatService.enforce_forced_joins', AsyncMock()),
        patch.object(Event, 'has_permission_async', AsyncMock(return_value=True)),
    ):
        async_to_sync(AuthModule(consumer).login)({'client_id': 'abc'})

    message, payload = consumer.send_json.await_args.args[0]
    assert message == 'authenticated'
    assert payload['event.config']['world']['live_features']['announcements'] is enabled
    assert [a['id'] for a in payload['announcements']] == ([str(active.pk)] if enabled else [])
