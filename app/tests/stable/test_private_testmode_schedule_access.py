import datetime as dt

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, RequestFactory
from django.urls import reverse
from django_scopes import scope, scopes_disabled

from eventyay.agenda.views import utils
from eventyay.base.models import SpeakerProfile, Submission, SubmissionType, Team
from eventyay.base.models.auth import StaffSession


User = get_user_model()


def _create_private_schedule(event, room, *, featured_speaker=False, featured_submission=False):
    with scope(event=event):
        speaker = User.objects.create_user(
            email='private-speaker@example.com',
            password='testpass123',
            fullname='Private Speaker Identity',
        )
        SpeakerProfile.objects.create(
            event=event,
            user=speaker,
            is_featured=featured_speaker,
        )
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        submission = Submission.objects.create(
            event=event,
            title='Private Test Talk',
            submission_type=submission_type,
            abstract='Private abstract',
            content_locale='en',
            is_featured=featured_submission,
        )
        submission.speakers.add(speaker)
        submission.accept()
        submission.confirm()
        slot = event.wip_schedule.talks.get(submission=submission)
        slot.room = room
        slot.start = event.datetime_from
        slot.end = event.datetime_from + dt.timedelta(minutes=30)
        slot.save()

        event.talks_published = True
        event.private_testmode = True
        event.settings.private_testmode_talks = True
        event.feature_flags['show_schedule'] = True
        if featured_speaker:
            event.feature_flags['show_featured_speakers'] = 'always'
        if featured_submission:
            event.feature_flags['show_featured'] = 'always'
        event.save()
        event.release_schedule('v1')
    return speaker, submission


def _grant_private_talk_access(
    event,
    user,
    *,
    force_hide_speaker_names=False,
    is_reviewer=False,
    can_change_submissions=False,
):
    with scopes_disabled():
        team = Team.objects.create(
            organizer=event.organizer,
            name=f'Private talk access {user.pk}',
            can_view_event_info=True,
            is_reviewer=is_reviewer,
            can_change_submissions=can_change_submissions,
            force_hide_speaker_names=force_hide_speaker_names,
        )
        team.limit_events.add(event)
        team.members.add(user)
    return team


def _schedule_nav_url(event):
    return str(event.urls.schedule)


@pytest.mark.django_db
def test_private_schedule_navigation_and_page_use_private_talk_access(client, event, room, user):
    speaker, _ = _create_private_schedule(event, room)
    _grant_private_talk_access(event, user)

    with scope(event=event):
        assert user.has_event_permission(event.organizer, event)
        assert not user.has_perm('base.list_schedule', event)

    client.force_login(user)
    landing = client.get(event.urls.base)
    assert landing.status_code == 200
    assert f'href="{_schedule_nav_url(event)}"' in landing.content.decode()

    schedule = client.get(event.urls.schedule)
    assert schedule.status_code == 200
    assert 'Private Test Talk' in schedule.content.decode()

    anonymous = Client()
    anonymous_landing = anonymous.get(event.urls.base)
    assert anonymous_landing.status_code == 200
    assert f'href="{_schedule_nav_url(event)}"' not in anonymous_landing.content.decode()
    assert f'href="{event.urls.speakers}"' not in anonymous_landing.content.decode()
    private_schedule = anonymous.get(event.urls.schedule)
    assert private_schedule.status_code != 200
    assert 'Private Test Talk' not in private_schedule.content.decode()
    speaker_page = anonymous.get(
        reverse(
            'agenda:speaker',
            kwargs={
                'organizer': event.organizer.slug,
                'event': event.slug,
                'code': speaker.code,
            },
        )
    )
    assert speaker_page.status_code != 200
    assert speaker.fullname not in speaker_page.content.decode()


@pytest.mark.django_db
def test_authenticated_user_without_private_access_cannot_open_schedule(client, event, room, user):
    _create_private_schedule(event, room)
    client.force_login(user)

    landing = client.get(event.urls.base)
    assert landing.status_code == 200
    assert f'href="{_schedule_nav_url(event)}"' not in landing.content.decode()

    schedule = client.get(event.urls.schedule)
    assert schedule.status_code != 200
    assert 'Private Test Talk' not in schedule.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize('can_change_submissions', [False, True])
def test_private_speaker_name_restrictions_apply_to_html_and_json(
    client,
    event,
    room,
    user,
    can_change_submissions,
):
    speaker, _ = _create_private_schedule(event, room)
    _grant_private_talk_access(
        event,
        user,
        force_hide_speaker_names=True,
        is_reviewer=True,
        can_change_submissions=can_change_submissions,
    )
    client.force_login(user)

    schedule = client.get(event.urls.schedule)
    assert schedule.status_code == 200
    assert 'Private Test Talk' in schedule.content.decode()
    assert speaker.fullname not in schedule.content.decode()

    widget_url = reverse(
        'agenda:widget.data',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    widget = client.get(widget_url)
    assert widget.status_code == 200
    assert 'Private Test Talk' in widget.content.decode()
    assert speaker.fullname not in widget.content.decode()

    landing = client.get(event.urls.base)
    assert landing.status_code == 200
    assert 'Private Speaker Identity' not in landing.content.decode()
    assert _schedule_nav_url(event) in landing.content.decode()
    assert f'href="{event.urls.speakers}"' not in landing.content.decode()

    speaker_list_html = client.get(event.urls.speakers)
    assert speaker_list_html.status_code != 200
    assert speaker.fullname not in speaker_list_html.content.decode()

    speaker_list = client.get(event.urls.speakers, {'format': 'json'})
    assert speaker_list.status_code != 200
    assert speaker.fullname not in speaker_list.content.decode()

    speaker_page = client.get(
        reverse(
            'agenda:speaker',
            kwargs={
                'organizer': event.organizer.slug,
                'event': event.slug,
                'code': speaker.code,
            },
        )
    )
    assert speaker_page.status_code != 200
    assert speaker.fullname not in speaker_page.content.decode()


@pytest.mark.django_db
def test_private_speaker_names_visible_when_another_team_allows_them(client, event, room, user):
    speaker, _ = _create_private_schedule(event, room)
    _grant_private_talk_access(
        event,
        user,
        force_hide_speaker_names=True,
        is_reviewer=True,
    )
    with scopes_disabled():
        team = Team.objects.create(
            organizer=event.organizer,
            name='Unrestricted private talk access',
            can_view_event_info=True,
            can_change_submissions=True,
        )
        team.limit_events.add(event)
        team.members.add(user)
    client.force_login(user)

    response = client.get(event.urls.speakers, {'format': 'json'})
    assert response.status_code == 200
    assert speaker.fullname in [item['name'] for item in response.json()['results']]


@pytest.mark.django_db
def test_track_chair_can_view_private_schedule_and_speaker_page(client, event, room, user):
    speaker, _ = _create_private_schedule(event, room)
    _grant_private_talk_access(event, user, can_change_submissions=True)
    client.force_login(user)

    landing = client.get(event.urls.base)
    assert landing.status_code == 200
    assert _schedule_nav_url(event) in landing.content.decode()
    assert f'href="{event.urls.speakers}"' in landing.content.decode()

    speaker_page = client.get(
        reverse(
            'agenda:speaker',
            kwargs={
                'organizer': event.organizer.slug,
                'event': event.slug,
                'code': speaker.code,
            },
        )
    )
    assert speaker_page.status_code == 200
    assert speaker.fullname in speaker_page.content.decode()


@pytest.mark.django_db
def test_administrator_can_view_private_schedule_and_speaker_page(client, event, room):
    speaker, _ = _create_private_schedule(event, room)
    admin = User.objects.create_superuser('admin@example.com', 'testpass123')
    client.force_login(admin)

    landing = client.get(event.urls.base)
    assert landing.status_code == 200
    assert f'href="{_schedule_nav_url(event)}"' in landing.content.decode()
    assert f'href="{event.urls.speakers}"' in landing.content.decode()

    schedule = client.get(event.urls.schedule)
    assert schedule.status_code == 200
    speaker_page = client.get(
        reverse(
            'agenda:speaker',
            kwargs={
                'organizer': event.organizer.slug,
                'event': event.slug,
                'code': speaker.code,
            },
        )
    )
    assert speaker_page.status_code == 200
    assert speaker.fullname in speaker_page.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize('authorized_first', [True, False])
def test_private_landing_schedule_is_never_shared_in_cache(
    event,
    room,
    user,
    settings,
    authorized_first,
):
    settings.CACHES = {
        'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'private-landing'}
    }
    _create_private_schedule(event, room, featured_speaker=True)
    _grant_private_talk_access(event, user)
    cache.clear()
    authorized = Client()
    authorized.force_login(user)
    anonymous = Client()
    clients = [authorized, anonymous] if authorized_first else [anonymous, authorized]
    with scope(event=event):
        cache_key = utils.landing_featured_widget_cache_key(event)

    for request_client in clients * 2:
        response = request_client.get(event.urls.base)
        assert response.status_code == 200
        if request_client is authorized:
            assert 'Private Test Talk' in response.content.decode()
        else:
            assert 'Private Test Talk' not in response.content.decode()
    assert cache.get(cache_key) is None


@pytest.mark.django_db
def test_private_landing_widget_keeps_public_cache_behavior(event, user, settings, mocker):
    settings.CACHES = {
        'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'public-landing'}
    }
    with scope(event=event):
        SpeakerProfile.objects.create(event=event, user=user, is_featured=True)
        event.feature_flags['show_featured_speakers'] = 'always'
        event.save(update_fields=['feature_flags'])
        cache_key = utils.landing_featured_widget_cache_key(event)

    cache.clear()
    build_widget = mocker.spy(utils, 'build_landing_featured_speakers_widget_schedule')
    first = utils.get_or_build_landing_featured_widget_schedule(event, user)
    assert first is not None
    assert cache.get(cache_key) is not None

    second = utils.get_or_build_landing_featured_widget_schedule(event, user)
    assert second == first
    build_widget.assert_called_once()


@pytest.mark.django_db
def test_private_speakers_list_cache_is_not_populated(client, event, room, user, settings):
    settings.CACHES = {
        'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'private-speakers'}
    }
    speaker, _ = _create_private_schedule(event, room)
    _grant_private_talk_access(event, user, can_change_submissions=True)
    cache.clear()
    client.force_login(user)

    json_request = RequestFactory().get(event.urls.speakers, {'format': 'json'})
    json_request.event = event
    with scope(event=event):
        json_cache_key = utils.speakers_list_json_cache_key(json_request)
        meta_cache_key = utils.speakers_list_meta_cache_key(event)

    json_response = client.get(event.urls.speakers, {'format': 'json'})
    assert json_response.status_code == 200
    assert speaker.code in [item['code'] for item in json_response.json()['results']]
    assert cache.get(json_cache_key) is None

    html_response = client.get(event.urls.speakers)
    assert html_response.status_code == 200
    assert cache.get(meta_cache_key) is None


@pytest.mark.django_db
def test_speaker_cannot_view_other_speaker_profile_in_private_testmode(client, event, room):
    speaker_one, _ = _create_private_schedule(event, room)
    with scope(event=event):
        speaker_two = User.objects.create_user(
            email='private-speaker-two@example.com',
            password='testpass123',
            fullname='Second Private Speaker',
        )
        SpeakerProfile.objects.create(event=event, user=speaker_two)
        submission_two = Submission.objects.create(
            event=event,
            title='Second Private Talk',
            submission_type=event.cfp.default_type,
            abstract='Second abstract',
            content_locale='en',
        )
        submission_two.speakers.add(speaker_two)
        submission_two.accept()
        submission_two.confirm()
        slot_two = event.wip_schedule.talks.get(submission=submission_two)
        slot_two.room = room
        slot_two.start = event.datetime_from + dt.timedelta(hours=1)
        slot_two.end = event.datetime_from + dt.timedelta(hours=1, minutes=30)
        slot_two.save()
        event.release_schedule('v2')

    client.force_login(speaker_one)
    own_profile = client.get(
        reverse(
            'agenda:speaker',
            kwargs={
                'organizer': event.organizer.slug,
                'event': event.slug,
                'code': speaker_one.code,
            },
        )
    )
    assert own_profile.status_code == 200

    other_profile = client.get(
        reverse(
            'agenda:speaker',
            kwargs={
                'organizer': event.organizer.slug,
                'event': event.slug,
                'code': speaker_two.code,
            },
        )
    )
    assert other_profile.status_code != 200
    assert speaker_two.fullname not in other_profile.content.decode()


@pytest.mark.django_db
def test_private_featured_schedule_payload_is_redacted_and_not_cached(event, room, user, mocker):
    _create_private_schedule(event, room, featured_submission=True)
    _grant_private_talk_access(event, user, force_hide_speaker_names=True, can_change_submissions=True)
    request = RequestFactory().get(event.urls.featured)
    request.user = user
    request.event = event
    cache.clear()
    get_cached_payload = mocker.spy(utils, 'get_cached_payload')
    store_cached_payload = mocker.spy(utils, 'store_cached_payload')

    with scope(event=event):
        first = utils.build_featured_schedule_payload(request)
        second = utils.build_featured_schedule_payload(request)

    assert first == second
    assert 'Private Test Talk' in [talk['title'] for talk in first['talks']]
    assert 'Private Speaker Identity' not in str(first)
    get_cached_payload.assert_not_called()
    store_cached_payload.assert_not_called()


@pytest.mark.django_db
def test_private_schedule_serialization_without_user_redacts_speaker_names(event, room):
    speaker, _ = _create_private_schedule(event, room)
    data = {'speakers': [{'name': speaker.fullname}], 'talks': []}

    with scope(event=event):
        serialized = utils.serialize_widget_schedule_data(data, event=event, user=None)

    assert speaker.fullname not in serialized


@pytest.mark.django_db
def test_active_staff_session_can_view_private_schedule_without_event_team(
    client,
    event,
    room,
    staff_user,
):
    speaker, _ = _create_private_schedule(event, room)
    client.force_login(staff_user)
    session_key = client.session.session_key
    StaffSession.objects.create(
        user=staff_user,
        session_key=session_key,
        comment='Private test-mode schedule access test',
    )

    landing = client.get(event.urls.base)
    assert landing.status_code == 200
    assert _schedule_nav_url(event) in landing.content.decode()
    schedule = client.get(event.urls.schedule, HTTP_ACCEPT='text/html')
    assert schedule.status_code == 200
    assert 'Private Test Talk' in schedule.content.decode()
    speaker_page = client.get(
        reverse(
            'agenda:speaker',
            kwargs={
                'organizer': event.organizer.slug,
                'event': event.slug,
                'code': speaker.code,
            },
        )
    )
    assert speaker_page.status_code == 200
    assert speaker.fullname in speaker_page.content.decode()


@pytest.mark.django_db
def test_staff_without_active_session_cannot_view_private_schedule(client, event, room, staff_user):
    _create_private_schedule(event, room)
    client.force_login(staff_user)

    landing = client.get(event.urls.base)
    assert landing.status_code == 200
    assert f'href="{_schedule_nav_url(event)}"' not in landing.content.decode()

    schedule = client.get(event.urls.schedule, HTTP_ACCEPT='text/html')
    assert schedule.status_code != 200
    assert 'Private Test Talk' not in schedule.content.decode()


@pytest.mark.django_db
def test_private_schedule_navigation_requires_a_current_schedule(client, event, user):
    _grant_private_talk_access(event, user)
    with scope(event=event):
        event.talks_published = True
        event.private_testmode = True
        event.settings.private_testmode_talks = True
        event.feature_flags['show_schedule'] = True
        event.save()
        assert event.current_schedule is None

    client.force_login(user)
    response = client.get(event.urls.base)
    assert response.status_code == 200
    assert f'href="{_schedule_nav_url(event)}"' not in response.content.decode()


@pytest.mark.django_db
def test_restricted_viewer_accept_text_plain_receives_redacted_html(
    client, event, room, user
):
    speaker, _ = _create_private_schedule(event, room)
    _grant_private_talk_access(
        event, user, force_hide_speaker_names=True, is_reviewer=True
    )
    client.force_login(user)

    plain = client.get(event.urls.schedule, HTTP_ACCEPT='text/plain')
    assert plain.status_code == 200
    assert plain.get('Content-Type', '').startswith('text/html')
    assert 'Private Test Talk' in plain.content.decode()
    assert speaker.fullname not in plain.content.decode()


@pytest.mark.django_db
def test_anonymous_private_landing_does_not_expose_speaker_names(event, room):
    speaker, _ = _create_private_schedule(event, room)
    anonymous = Client()
    landing = anonymous.get(event.urls.base)
    assert landing.status_code == 200
    assert speaker.fullname not in landing.content.decode()
    assert 'Private Speaker Identity' not in landing.content.decode()
