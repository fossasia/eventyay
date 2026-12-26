"""Event pages read and write the per-event speaker name and photo (#7992)."""

import datetime as dt
import io
import re
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests
from bs4 import BeautifulSoup
from django.contrib.auth.models import AnonymousUser
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import render_to_string
from django.test import RequestFactory, override_settings
from django.utils import timezone, translation
from django_scopes import scope, scopes_disabled
from kombu.exceptions import OperationalError
from PIL import Image
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from eventyay.agenda.views.speaker import SpeakerList as PublicSpeakerList
from eventyay.agenda.views.utils import (
    build_speaker_cards,
    get_featured_speaker_profile_by_code,
    get_public_featured_speaker_profiles,
)
from eventyay.api.serializers.speaker import SpeakerSerializer, SpeakerUpdateSerializer
from eventyay.api.views.speaker import SpeakerSearchFilter
from eventyay.base.models import CachedFile, Event, Room, SpeakerProfile, Submission, SubmissionType, TalkSlot, User
from eventyay.base.services.talkimport import _upsert_session_speaker, import_speaker_records
from eventyay.common.image import create_thumbnail, process_image
from eventyay.orga.forms.schedule import ScheduleExportForm
from eventyay.orga.forms.speaker import SpeakerExportForm
from eventyay.orga.views.organizer import speaker_autocomplete_results
from eventyay.person.forms.profile import SpeakerProfileForm
from eventyay.person.tasks import ensure_speaker_photo_thumbnails, process_speaker_photo
from eventyay.schedule.exporters import FrabJsonExporter, FrabXmlExporter


def _png_bytes(color='red', side=600):
    buffer = io.BytesIO()
    Image.new('RGB', (side, side), color=color).save(buffer, format='PNG')
    return buffer.getvalue()


def _stem(name):
    return Path(name).stem


@pytest.fixture(autouse=True)
def media_root(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    return tmp_path


@pytest.fixture
def other_event(organizer):
    now = timezone.now()
    return Event.objects.create(
        organizer=organizer,
        name='Other Event',
        slug='otherevent',
        date_from=now + timedelta(days=60),
        date_to=now + timedelta(days=62),
        currency='USD',
        locale='en',
        email='other@example.com',
    )


@pytest.fixture
def speaker(user):
    user.avatar.save('speaker.png', ContentFile(_png_bytes()), save=True)
    return user


@pytest.fixture
def profile_for(django_capture_on_commit_callbacks):
    """Return the speaker's event profile, with its account photo copy done."""

    def _get(user, event):
        with scopes_disabled(), django_capture_on_commit_callbacks(execute=True):
            profile = user.event_profile(event)
        profile.refresh_from_db()
        return profile

    return _get


@pytest.fixture
def released_schedule(event, speaker):
    """A released schedule with one session given by `speaker`."""
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        submission = Submission.objects.create(
            title='Keynote', event=event, submission_type=submission_type, content_locale='en'
        )
        submission.speakers.add(speaker)
        submission.accept()
        submission.confirm()
        room = Room.objects.create(event=event, name='Main Hall')
        slot = {
            'is_visible': True,
            'start': event.date_from + dt.timedelta(hours=10),
            'end': event.date_from + dt.timedelta(hours=11),
            'room': room,
        }
        TalkSlot.objects.update_or_create(submission=submission, schedule=event.wip_schedule, defaults=slot)
        # This English-only fixture can skip warming schedule caches for other locales.
        with override_settings(LANGUAGES=[('en', 'English')]), translation.override('en'):
            event.release_schedule('v1')
        TalkSlot.objects.update_or_create(submission=submission, schedule=event.current_schedule, defaults=slot)
        return event.current_schedule


@pytest.mark.django_db
def test_profile_form_saves_name_and_photo_to_this_event_only(
    speaker, event, other_event, profile_for, django_capture_on_commit_callbacks
):
    other_profile = profile_for(speaker, other_event)
    profile = profile_for(speaker, event)
    account_photo = speaker.avatar.name
    other_photo = other_profile.photo.name

    with scope(event=event), django_capture_on_commit_callbacks(execute=True):
        form = SpeakerProfileForm(
            data={'fullname': 'Dr. Test', 'biography': 'Bio'},
            files={'avatar': SimpleUploadedFile('new.png', _png_bytes('blue', side=600), content_type='image/png')},
            event=event,
            user=speaker,
            with_email=False,
        )
        assert form.is_valid(), form.errors
        form.save()

    profile.refresh_from_db()
    other_profile.refresh_from_db()
    speaker.refresh_from_db()
    assert profile.display_name == 'Dr. Test'
    assert profile.photo.name != other_photo
    assert profile.photo.name.startswith('speaker_photos/')
    assert speaker.fullname == 'Test User'
    assert speaker.avatar.name == account_photo
    assert other_profile.display_name == 'Test User'
    assert other_profile.photo.name == other_photo


@pytest.mark.django_db
def test_profile_form_clearing_photo_keeps_account_photo(
    speaker, event, profile_for, django_capture_on_commit_callbacks
):
    profile = profile_for(speaker, event)
    assert profile.has_own_photo

    with scope(event=event), django_capture_on_commit_callbacks(execute=True):
        form = SpeakerProfileForm(
            data={'fullname': 'Test User', 'biography': 'Bio', 'avatar-clear': 'on'},
            event=event,
            user=speaker,
            with_email=False,
        )
        assert form.is_valid(), form.errors
        form.save()

    profile.refresh_from_db()
    speaker.refresh_from_db()
    assert not profile.photo
    assert speaker.avatar.name


@pytest.mark.django_db
def test_profile_form_starts_from_event_values(speaker, event, profile_for):
    profile = profile_for(speaker, event)
    profile.display_name = 'Stage Name'
    profile.save()

    with scope(event=event):
        form = SpeakerProfileForm(event=event, user=speaker, with_email=False)
        preview_url = form.avatar_preview_url

    assert form.fields['fullname'].initial == 'Stage Name'
    assert form.fields['avatar'].initial.name == profile.photo.name
    assert _stem(profile.photo.name) in preview_url
    assert _stem(speaker.avatar.name) not in preview_url


@pytest.mark.django_db
def test_profile_form_gives_new_account_its_first_name(event):
    with scope(event=event):
        form = SpeakerProfileForm(
            data={'fullname': 'New Speaker', 'email': 'new@example.org', 'biography': 'Bio'},
            event=event,
            ignore_first_time_exclude=True,
        )
        assert form.is_valid(), form.errors
        profile = form.save()

    assert profile.display_name == 'New Speaker'
    assert profile.user.fullname == 'New Speaker'
    assert profile.user.email == 'new@example.org'


@pytest.mark.django_db
def test_schedule_and_speaker_cards_show_event_name_and_photo(speaker, event, released_schedule, profile_for):
    profile = profile_for(speaker, event)
    profile.display_name = 'Stage Name'
    profile.save()

    with scope(event=event):
        data = released_schedule.build_data()
        cards = build_speaker_cards(SpeakerProfile.objects.filter(pk=profile.pk).select_related('user'), event)
        speaker_names = released_schedule.talks.first().submission.display_speaker_names

    schedule_speaker = next(item for item in data['speakers'] if item['code'] == speaker.code)
    assert schedule_speaker['name'] == 'Stage Name'
    assert _stem(profile.photo.name) in schedule_speaker['avatar']
    assert _stem(speaker.avatar.name) not in schedule_speaker['avatar']
    assert cards[0]['name'] == 'Stage Name'
    assert _stem(profile.photo.name) in cards[0]['avatar']
    assert speaker_names == 'Stage Name'


@pytest.mark.django_db
def test_public_speaker_photo_attribution_respects_request_and_visibility(
    speaker, event, profile_for, released_schedule
):
    profile = profile_for(speaker, event)
    profile.photo_source = 'Photo by Example'
    profile.photo_license = 'CC BY 4.0'
    profile.save()
    event.cfp.fields['avatar_source']['public'] = True
    event.cfp.fields['avatar_license']['public'] = False
    event.cfp.save(update_fields=['fields'])
    request = Request(APIRequestFactory().get('/'))
    request.user = AnonymousUser()
    request.event = event

    with scope(event=event):
        card = build_speaker_cards(SpeakerProfile.objects.filter(pk=profile.pk).select_related('user'), event)[0]
        api_data = SpeakerSerializer(profile, context={'event': event, 'request': request}).data
        schedule_data = released_schedule.build_data()
        compact_schedule_data = released_schedule.build_data(compact=True)

    assert card['avatar_source'] == 'Photo by Example'
    assert 'avatar_license' not in card
    assert api_data['avatar_source'] == 'Photo by Example'
    assert 'avatar_license' not in api_data
    schedule_speaker = next(item for item in schedule_data['speakers'] if item['code'] == speaker.code)
    assert schedule_speaker['avatar_source'] == 'Photo by Example'
    assert 'avatar_license' not in schedule_speaker
    compact_speaker = next(item for item in compact_schedule_data['speakers'] if item['code'] == speaker.code)
    assert 'avatar_source' not in compact_speaker
    assert 'avatar_license' not in compact_speaker

    event.cfp.fields['avatar_source']['public'] = False
    event.cfp.fields['avatar_license']['public'] = True
    event.cfp.save(update_fields=['fields'])
    with scope(event=event):
        card = build_speaker_cards(SpeakerProfile.objects.filter(pk=profile.pk).select_related('user'), event)[0]
        api_data = SpeakerSerializer(profile, context={'event': event, 'request': request}).data
        schedule_data = released_schedule.build_data()

    assert 'avatar_source' not in card
    assert card['avatar_license'] == 'CC BY 4.0'
    assert 'avatar_source' not in api_data
    assert api_data['avatar_license'] == 'CC BY 4.0'
    schedule_speaker = next(item for item in schedule_data['speakers'] if item['code'] == speaker.code)
    assert 'avatar_source' not in schedule_speaker
    assert schedule_speaker['avatar_license'] == 'CC BY 4.0'

    event.cfp.fields['avatar']['public'] = False
    event.cfp.save(update_fields=['fields'])
    with scope(event=event):
        card = build_speaker_cards(SpeakerProfile.objects.filter(pk=profile.pk).select_related('user'), event)[0]
        api_data = SpeakerSerializer(profile, context={'event': event, 'request': request}).data
        schedule_data = released_schedule.build_data()

    assert 'avatar_license' not in card
    assert 'avatar_license' not in api_data
    schedule_speaker = next(item for item in schedule_data['speakers'] if item['code'] == speaker.code)
    assert 'avatar_license' not in schedule_speaker

    event.cfp.fields['avatar']['public'] = True
    event.cfp.fields['avatar_source']['visibility'] = 'do_not_ask'
    event.cfp.save(update_fields=['fields'])
    with scope(event=event):
        card = build_speaker_cards(SpeakerProfile.objects.filter(pk=profile.pk).select_related('user'), event)[0]
        api_data = SpeakerSerializer(profile, context={'event': event, 'request': request}).data
        schedule_data = released_schedule.build_data()

    assert 'avatar_source' not in card
    assert 'avatar_source' not in api_data
    schedule_speaker = next(item for item in schedule_data['speakers'] if item['code'] == speaker.code)
    assert 'avatar_source' not in schedule_speaker


@pytest.mark.django_db
def test_removed_event_photo_is_not_replaced_by_account_photo(speaker, event, released_schedule, profile_for):
    profile = profile_for(speaker, event)
    profile.photo = None
    profile.save()

    with scope(event=event):
        data = released_schedule.build_data()

    schedule_speaker = next(item for item in data['speakers'] if item['code'] == speaker.code)
    assert schedule_speaker['avatar'] is None


@pytest.mark.django_db
def test_api_reads_and_writes_event_name_and_photo(speaker, event, profile_for):
    profile = profile_for(speaker, event)
    profile.display_name = 'Stage Name'
    profile.save()

    with scope(event=event):
        assert SpeakerSerializer(profile).data['fullname'] == 'Stage Name'
        request = Request(APIRequestFactory().patch('/'))
        request.user = speaker
        upload = CachedFile.objects.create(
            expires=timezone.now() + timedelta(days=1),
            filename='api.png',
            type='image/png',
            session_key=f'api-upload-{type(speaker)}-{speaker.pk}',
        )
        upload.file.save('api.png', ContentFile(_png_bytes('green', side=600)))
        serializer = SpeakerUpdateSerializer(
            profile,
            data={'fullname': 'API Name', 'avatar': f'file:{upload.pk}'},
            partial=True,
            context={'request': request, 'event': event},
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()

    profile.refresh_from_db()
    speaker.refresh_from_db()
    assert profile.display_name == 'API Name'
    assert profile.photo.name.startswith('speaker_photos/')
    assert speaker.fullname == 'Test User'
    assert speaker.avatar.name.startswith('avatars/')


@pytest.mark.django_db
def test_organizer_adding_existing_speaker_names_them_for_this_event_only(speaker, event, other_event, profile_for):
    other_profile = profile_for(speaker, other_event)
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        submission = Submission.objects.create(
            title='Panel', event=event, submission_type=submission_type, content_locale='en'
        )
        submission.add_speaker(email=speaker.email, name='Panel Name', send_immediately=False)
        profile = SpeakerProfile.objects.get(user=speaker, event=event)

    speaker.refresh_from_db()
    other_profile.refresh_from_db()
    assert profile.display_name == 'Panel Name'
    assert speaker.fullname == 'Test User'
    assert other_profile.display_name == 'Test User'


@pytest.mark.django_db
def test_profile_form_updates_existing_profile_when_user_is_set_late(speaker, event, profile_for):
    profile = profile_for(speaker, event)

    with scope(event=event):
        form = SpeakerProfileForm(data={'fullname': 'Late Name', 'biography': 'Late bio'}, event=event)
        assert form.is_valid(), form.errors
        form.user = speaker
        form.save()
        profiles = list(SpeakerProfile.objects.filter(user=speaker, event=event))

    assert [p.pk for p in profiles] == [profile.pk]
    assert profiles[0].display_name == 'Late Name'
    assert profiles[0].biography == 'Late bio'


@pytest.mark.django_db
def test_removed_profile_shows_placeholder_and_no_photo(speaker, event, released_schedule, profile_for):
    profile = profile_for(speaker, event)
    assert profile.has_own_photo
    profile.display_name = ''
    profile.removed_at = timezone.now()
    profile.save()

    with scope(event=event):
        submission = released_schedule.talks.first().submission
        data = released_schedule.build_data()

    assert profile.get_display_name() == 'Removed speaker'
    assert profile.public_name == 'Removed speaker'
    assert profile.get_photo_url() == ''
    assert not profile.has_photo
    assert submission.display_speaker_names == 'Removed speaker'
    assert 'Test User' not in submission.display_speaker_names
    schedule_speaker = next(item for item in data['speakers'] if item['code'] == speaker.code)
    assert schedule_speaker['name'] == 'Removed speaker'
    assert schedule_speaker['avatar'] is None


@pytest.mark.django_db
def test_exports_use_event_name_and_photo_details(speaker, event, released_schedule, profile_for):

    profile = profile_for(speaker, event)
    profile.display_name = 'Stage Name'
    profile.photo_source = 'Event source'
    profile.photo_license = 'Event license'
    profile.save()

    with scope(event=event):
        form = SpeakerExportForm(event=event)
        speaker._profile = profile
        *_file_info, xml = FrabXmlExporter(event, schedule=released_schedule).render()

    assert form._get_fullname_value(speaker) == 'Stage Name'
    assert form._get_avatar_source_value(speaker) == 'Event source'
    assert form._get_avatar_license_value(speaker) == 'Event license'
    assert re.findall(r'<person id=[^>]*>([^<]*)</person>', xml) == ['Stage Name']


@pytest.mark.django_db
def test_organizer_speaker_list_shows_event_name(client, user, team, speaker, event, released_schedule, profile_for):
    team.can_change_submissions = True
    team.is_reviewer = False
    team.save()
    client.force_login(user)
    profile = profile_for(speaker, event)
    profile.display_name = 'Stage Name'
    profile.save()

    response = client.get(event.orga_urls.speakers, {'sort': 'speaker_name'})

    assert response.status_code == 200
    table = BeautifulSoup(response.content.decode(), 'html.parser').select_one('.speaker-list-table')
    rows = table.select('tbody tr')
    assert any('Stage Name' in row.get_text() for row in rows)
    assert not any('Test User' in row.get_text() for row in rows)


@pytest.mark.django_db
def test_public_api_search_matches_the_name_the_public_sees(speaker, event, other_event, profile_for, user):
    profile = profile_for(speaker, event)
    profile.display_name = 'Stage Name'
    profile.save()
    view = SimpleNamespace(is_orga=False)

    def search(term):
        request = Request(APIRequestFactory().get('/', {'search': term}))
        with scope(event=event):
            queryset = SpeakerProfile.objects.filter(event=event)
            return list(SpeakerSearchFilter().filter_queryset(request, queryset, view))

    assert search('Stage') == [profile]
    assert search('Test User') == []

    profile.display_name = ''
    profile.save()
    assert search('Test User') == [profile]

    profile.removed_at = timezone.now()
    profile.save()
    assert search('Test User') == []


@pytest.mark.django_db
def test_event_speaker_autocomplete_uses_event_name(speaker, event, profile_for):
    profile = profile_for(speaker, event)
    profile.display_name = 'Stage Name'
    profile.save()

    by_event_name = speaker_autocomplete_results(event=event, search='Stage')
    by_account_name = speaker_autocomplete_results(event=event, search='Test User')

    assert [item['name'] for item in by_event_name] == ['Stage Name']
    assert [item['name'] for item in by_account_name] == ['Stage Name']


def _frab_persons(event, schedule):
    with scope(event=event):
        data = FrabJsonExporter(event, schedule=schedule).get_data()
    days = data['conference']['days']
    return [
        person for day in days for talks in day['rooms'].values() for talk in talks for person in talk['persons']
    ]


@pytest.mark.django_db
def test_frab_json_uses_event_name_and_respects_public_avatar(speaker, event, released_schedule, profile_for):
    profile = profile_for(speaker, event)
    profile.display_name = 'Stage Name'
    profile.save()

    persons = _frab_persons(event, released_schedule)
    assert persons[0]['name'] == 'Stage Name'
    assert _stem(profile.photo.name) in persons[0]['avatar']

    event.cfp.fields['avatar'] = {**event.cfp.fields.get('avatar', {}), 'visibility': 'optional', 'public': False}
    event.cfp.save()
    assert _frab_persons(event, released_schedule)[0]['avatar'] is None


@pytest.mark.django_db
def test_session_export_uses_event_name_and_never_an_email(speaker, event, released_schedule, profile_for):
    profile = profile_for(speaker, event)
    profile.display_name = 'Stage Name'
    profile.save()

    with scope(event=event):
        submission = Submission.objects.get(pk=released_schedule.talks.first().submission.pk)
        form = ScheduleExportForm(event=event)
        assert form._get_speaker_names_value(submission) == ['Stage Name']

        profile.display_name = ''
        profile.save()
        speaker.fullname = ''
        speaker.save(update_fields=['fullname'])
        submission = Submission.objects.get(pk=submission.pk)
        assert form._get_speaker_names_value(submission) == []


@pytest.mark.django_db
def test_unnamed_account_takes_its_first_name_from_api_and_add_speaker(event, profile_for):
    api_user = User.objects.create_user(email='api@example.org', password='x')
    added_user = User.objects.create_user(email='added@example.org', password='x')
    api_profile = profile_for(api_user, event)
    profile_for(added_user, event)

    with scope(event=event):
        serializer = SpeakerUpdateSerializer(api_profile, data={'fullname': 'API Name'}, partial=True)
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        submission = Submission.objects.create(
            title='Panel', event=event, submission_type=submission_type, content_locale='en'
        )
        submission.add_speaker(email=added_user.email, name='Added Name', send_immediately=False)

    api_user.refresh_from_db()
    added_user.refresh_from_db()
    assert api_user.fullname == 'API Name'
    assert added_user.fullname == 'Added Name'


@pytest.mark.django_db
def test_public_speaker_list_hides_removed_profiles(speaker, event, released_schedule, profile_for):
    profile = profile_for(speaker, event)
    view = PublicSpeakerList()
    view.request = RequestFactory().get('/', {'q': 'Test'})
    view.request.event = event

    with scope(event=event):
        assert list(view.get_queryset()) == [profile]
        profile.removed_at = timezone.now()
        profile.save()
        assert list(view.get_queryset()) == []


@pytest.mark.django_db
def test_organizer_reorder_without_featured_filter_saves_order(client, user, team, event, profile_for):
    team.can_change_submissions = True
    team.is_reviewer = False
    team.save()
    client.force_login(user)
    first = profile_for(User.objects.create_user(email='a@example.org', password='x', fullname='Ada'), event)
    second = profile_for(User.objects.create_user(email='b@example.org', password='x', fullname='Bea'), event)

    response = client.post(event.orga_urls.speakers, {'order': f'{second.pk},{first.pk}'})

    assert response.status_code == 204
    first.refresh_from_db()
    second.refresh_from_db()
    assert second.position < first.position


@pytest.mark.django_db
def test_photo_thumbnails_are_not_stored_for_a_replaced_photo(speaker, event, profile_for, monkeypatch):
    profile = profile_for(speaker, event)
    original = profile.photo.name

    real_create = create_thumbnail

    def replace_photo_first(image, size, **kwargs):
        # A profile edit commits while the task is still working on the old photo.
        with scope(event=event):
            SpeakerProfile.objects.filter(pk=profile.pk).update(photo='speaker_photos/newer.png', display_name='Edited')
        return real_create(image, size, **kwargs)

    monkeypatch.setattr('eventyay.person.tasks.create_thumbnail', replace_photo_first)
    ensure_speaker_photo_thumbnails(event.pk, [profile.pk])

    profile.refresh_from_db()
    assert profile.photo.name == 'speaker_photos/newer.png'
    assert profile.display_name == 'Edited'
    assert not profile.photo_thumbnail
    assert not profile.photo_thumbnail_tiny
    assert original != profile.photo.name


@pytest.mark.django_db
def test_photo_thumbnails_are_stored_for_the_current_photo(speaker, event, profile_for):
    profile = profile_for(speaker, event)

    old_thumbnail = default_storage.save('speaker_photos/old_thumbnail.png', ContentFile(_png_bytes()))
    with scope(event=event):
        SpeakerProfile.objects.filter(pk=profile.pk).update(photo_thumbnail=old_thumbnail)

    ensure_speaker_photo_thumbnails(event.pk, [profile.pk])

    profile.refresh_from_db()
    for thumbnail in (profile.photo_thumbnail, profile.photo_thumbnail_tiny):
        assert thumbnail.name.endswith('.webp')
        assert thumbnail.storage.exists(thumbnail.name)
    assert not default_storage.exists(old_thumbnail)


@pytest.mark.django_db
def test_new_photo_is_compressed_before_its_thumbnails_are_made(speaker, event, profile_for):
    profile = profile_for(speaker, event)

    process_speaker_photo(event.pk, profile.pk)

    profile.refresh_from_db()
    assert profile.photo.name.endswith('.webp')
    assert profile.photo.storage.exists(profile.photo.name)
    for thumbnail in (profile.photo_thumbnail, profile.photo_thumbnail_tiny):
        assert thumbnail.storage.exists(thumbnail.name)
        assert Path(thumbnail.name).stem.startswith(Path(profile.photo.name).stem)


@pytest.mark.django_db
def test_photo_compression_keeps_a_photo_edited_meanwhile(speaker, event, profile_for, media_root, monkeypatch):
    profile = profile_for(speaker, event)
    uncompressed = default_storage.save('speaker_photos/uncompressed.png', ContentFile(_png_bytes()))
    with scope(event=event):
        SpeakerProfile.objects.filter(pk=profile.pk).update(photo=uncompressed)
    profile.refresh_from_db()
    compressed_stem = Path(profile.photo.name).stem
    newer = default_storage.save('speaker_photos/newer.png', ContentFile(_png_bytes('blue')))

    real_process_image = process_image

    def edit_first(**kwargs):
        # The speaker saves another photo while this task compresses the first.
        with scope(event=event):
            SpeakerProfile.objects.filter(pk=profile.pk).update(photo=newer)
        return real_process_image(**kwargs)

    monkeypatch.setattr('eventyay.person.tasks.process_image', edit_first)
    process_speaker_photo(event.pk, profile.pk)

    profile.refresh_from_db()
    assert profile.photo.name == newer
    assert default_storage.exists(newer)
    assert not [path for path in media_root.rglob(f'{compressed_stem}*.webp')]


@pytest.mark.django_db
def test_api_update_does_not_overwrite_concurrent_account_name_or_replaced_photo(speaker, event, profile_for):
    profile = profile_for(speaker, event)
    with scope(event=event):
        speaker.fullname = ''
        speaker.save(update_fields=['fullname'])
        profile.display_name = ''
        profile.save(update_fields=['display_name'])

    request = Request(APIRequestFactory().patch('/'))
    request.event = event

    # Case 1: bio-only PATCH must not write back a stale photo filename.
    bio_serializer = SpeakerUpdateSerializer(
        instance=profile,
        data={'biography': 'Updated bio'},
        partial=True,
        context={'request': request},
    )
    assert bio_serializer.is_valid(), bio_serializer.errors
    with scope(event=event):
        SpeakerProfile.objects.filter(pk=profile.pk).update(photo='speaker_photos/replaced.webp')
        bio_serializer.save()
    profile.refresh_from_db()
    assert profile.biography == 'Updated bio'
    assert profile.photo.name == 'speaker_photos/replaced.webp'

    # Case 2: concurrent account name commit is preserved when event name is saved.
    name_serializer = SpeakerUpdateSerializer(
        instance=profile,
        data={'fullname': 'Stage Name'},
        partial=True,
        context={'request': request},
    )
    assert name_serializer.is_valid(), name_serializer.errors
    User.objects.filter(pk=speaker.pk).update(fullname='Concurrent Account Name')
    with scope(event=event):
        name_serializer.save()
    speaker.refresh_from_db()
    profile.refresh_from_db()
    assert speaker.fullname == 'Concurrent Account Name'
    assert profile.display_name == 'Stage Name'


@pytest.mark.django_db
def test_session_import_updates_event_name_without_overwriting_account_name(speaker, event, other_event, profile_for):
    profile = profile_for(speaker, event)
    other_profile = profile_for(speaker, other_event)
    unnamed = User.objects.create_user(email='unnamed-import@example.org', password='x', fullname='')

    with scope(event=event):
        returned = _upsert_session_speaker(event, speaker.code, 'Stage Name')
        assert returned == speaker
        matched_by_event_name = _upsert_session_speaker(event, '', 'Stage Name')
        assert matched_by_event_name == speaker
        unnamed_returned = _upsert_session_speaker(event, unnamed.code, 'First Account Name')
        assert unnamed_returned == unnamed
        assert unnamed_returned.fullname == 'First Account Name'
        assert unnamed_returned.event_profile(event).display_name == 'First Account Name'

    speaker.refresh_from_db()
    profile.refresh_from_db()
    other_profile.refresh_from_db()
    unnamed.refresh_from_db()
    assert speaker.fullname == 'Test User'
    assert profile.display_name == 'Stage Name'
    assert other_profile.display_name == 'Test User'
    assert unnamed.fullname == 'First Account Name'


@pytest.mark.django_db
def test_organizer_speaker_list_sorts_case_insensitively_and_accepts_legacy_sort_key(
    client, user, team, event, profile_for
):
    team.can_change_submissions = True
    team.is_reviewer = False
    team.save()
    client.force_login(user)

    bob = profile_for(User.objects.create_user(email='b@example.org', password='x', fullname='Bob'), event)
    alice = profile_for(User.objects.create_user(email='a@example.org', password='x', fullname='alice'), event)
    charlie = profile_for(User.objects.create_user(email='c@example.org', password='x', fullname='Charlie'), event)
    with scope(event=event):
        bob.display_name = 'Bob'
        bob.save(update_fields=['display_name'])
        alice.display_name = 'alice'
        alice.save(update_fields=['display_name'])
        charlie.display_name = 'Charlie'
        charlie.save(update_fields=['display_name'])

    for sort_param, expected in (
        ('speaker_name', [alice, bob, charlie]),
        ('-speaker_name', [charlie, bob, alice]),
        ('user__fullname', [alice, bob, charlie]),
        ('-user__fullname', [charlie, bob, alice]),
    ):
        response = client.get(f'{event.orga_urls.speakers}?sort={sort_param}')
        assert response.status_code == 200
        assert list(response.context['speakers']) == expected
        expected_active = 'speaker_name' if not sort_param.startswith('-') else '-speaker_name'
        assert response.context['current_sort'] == expected_active


@pytest.mark.django_db
def test_profile_form_names_reused_unnamed_account_and_keeps_concurrent_photo(event, organizer, profile_for):
    unnamed = User.objects.create_user(email='reuse-unnamed@example.org', password='x', fullname='')
    named = User.objects.create_user(email='reuse-named@example.org', password='x', fullname='Account Name')
    with scope(event=event):
        submission_type = SubmissionType.objects.create(event=event, name='Talk')
        sub_a = Submission.objects.create(
            title='Talk A', event=event, submission_type=submission_type, content_locale='en'
        )
        sub_a.speakers.add(unnamed)
        sub_b = Submission.objects.create(
            title='Talk B', event=event, submission_type=submission_type, content_locale='en'
        )
        sub_b.speakers.add(named)

        form_unnamed = SpeakerProfileForm(
            data={'fullname': 'Stage Unnamed', 'email': unnamed.email, 'biography': 'Bio'},
            event=event,
            ignore_first_time_exclude=True,
        )
        assert form_unnamed.is_valid(), form_unnamed.errors
        profile_unnamed = form_unnamed.save()

        form_named = SpeakerProfileForm(
            data={'fullname': 'Stage Named', 'email': named.email, 'biography': 'Bio'},
            event=event,
            ignore_first_time_exclude=True,
        )
        assert form_named.is_valid(), form_named.errors
        profile_named = form_named.save()

    unnamed.refresh_from_db()
    named.refresh_from_db()
    assert profile_unnamed.user == unnamed
    assert profile_named.user == named
    assert unnamed.fullname == 'Stage Unnamed'
    assert profile_unnamed.display_name == 'Stage Unnamed'
    assert named.fullname == 'Account Name'
    assert profile_named.display_name == 'Stage Named'

    # Name-only edit on an existing profile must not overwrite a concurrent photo replacement.
    named.avatar.save('named.png', ContentFile(_png_bytes()), save=True)
    existing = profile_for(named, event)
    with scope(event=event):
        edit_form = SpeakerProfileForm(
            data={'fullname': 'Renamed Only', 'email': named.email, 'biography': 'Updated bio'},
            event=event,
            user=named,
        )
        assert edit_form.is_valid(), edit_form.errors
        SpeakerProfile.objects.filter(pk=existing.pk).update(
            photo='speaker_photos/concurrent.webp',
            photo_thumbnail='speaker_photos/concurrent_thumb.webp',
        )
        edit_form.save()

    existing.refresh_from_db()
    assert existing.display_name == 'Renamed Only'
    assert existing.photo.name == 'speaker_photos/concurrent.webp'
    assert existing.photo_thumbnail.name == 'speaker_photos/concurrent_thumb.webp'


@pytest.mark.django_db
def test_photo_rename_bumps_schedule_cache_even_if_thumbnail_creation_fails(
    speaker, event, profile_for, monkeypatch
):
    profile = profile_for(speaker, event)
    uncompressed = default_storage.save('speaker_photos/uncompressed.png', ContentFile(_png_bytes()))
    with scope(event=event):
        SpeakerProfile.objects.filter(pk=profile.pk).update(photo=uncompressed)
    bumped = []

    def fail_thumbnail(*args, **kwargs):
        raise OSError('thumbnail failure')

    monkeypatch.setattr('eventyay.person.tasks.create_thumbnail', fail_thumbnail)
    monkeypatch.setattr('eventyay.person.tasks.bump_schedule_cache_version_on_commit', bumped.append)

    process_speaker_photo(event.pk, profile.pk)

    profile.refresh_from_db()
    assert profile.photo.name.endswith('.webp')
    assert bumped == [event.pk]


@pytest.mark.django_db
def test_removed_speaker_is_left_out_of_public_lists(speaker, event, profile_for):
    profile = profile_for(speaker, event)
    profile.is_featured = True
    profile.removed_at = timezone.now()
    profile.save()
    request = Request(APIRequestFactory().get('/'))

    with scope(event=event):
        listed = SpeakerSearchFilter().filter_queryset(
            request, SpeakerProfile.objects.filter(event=event), SimpleNamespace(is_orga=False)
        )
        assert not listed.exists()
        assert get_public_featured_speaker_profiles(event) == []
        assert get_featured_speaker_profile_by_code(event, speaker.code) is None


@pytest.mark.django_db
def test_stale_profile_form_does_not_undo_a_removal_or_feature(speaker, event, profile_for):
    profile_for(speaker, event)
    removed_at = timezone.now()

    with scope(event=event):
        data = {'fullname': 'Edited', 'biography': 'Bio', 'email': speaker.email}
        form = SpeakerProfileForm(data=data, event=event, user=speaker)
        assert form.is_valid(), form.errors
        SpeakerProfile.objects.filter(event=event, user=speaker).update(removed_at=removed_at, is_featured=True)
        form.save()
        profile = SpeakerProfile.objects.get(event=event, user=speaker)

    assert profile.display_name == 'Edited'
    assert profile.removed_at == removed_at
    assert profile.is_featured


@pytest.mark.django_db
def test_photo_save_survives_an_unavailable_task_broker(
    speaker, event, profile_for, monkeypatch, django_capture_on_commit_callbacks
):
    profile = profile_for(speaker, event)

    def unavailable(*args, **kwargs):
        raise OperationalError('broker is down')

    monkeypatch.setattr(process_speaker_photo, 'apply_async', unavailable)
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        profile.queue_photo_processing()

    assert len(callbacks) == 1


@pytest.mark.django_db
def test_import_finds_speaker_by_account_name_when_event_name_differs(speaker, event, profile_for):
    profile = profile_for(speaker, event)
    profile.display_name = 'Stage Name'
    profile.save()
    accounts = User.objects.count()

    with scope(event=event):
        assert _upsert_session_speaker(event, '', 'Test User') == speaker

    assert User.objects.count() == accounts


@pytest.mark.django_db
def test_rendering_a_speaker_name_does_not_write_back_the_loaded_profile(
    speaker, event, profile_for, django_capture_on_commit_callbacks
):
    profile = profile_for(speaker, event)
    with scope(event=event):
        SpeakerProfile.objects.filter(pk=profile.pk).update(photo_thumbnail=None, photo_thumbnail_tiny=None)
        loaded = SpeakerProfile.objects.get(pk=profile.pk)
        SpeakerProfile.objects.filter(pk=profile.pk).update(display_name='Saved Meanwhile')

        with django_capture_on_commit_callbacks(execute=True):
            html = render_to_string('orga/includes/user_name.html', {'speaker_profile': loaded})

    profile.refresh_from_db()
    assert loaded.photo.url.rsplit('/', 1)[-1] in html
    assert profile.display_name == 'Saved Meanwhile'
    assert profile.photo_thumbnail_tiny


def _import_with_photo_url(event, acting_user, email, name, **requests_get):
    record = {
        'email': email,
        'full_name': name,
        'biography': 'Bio',
        'avatar_url': 'https://example.com/photo.png',
        'avatar_source': 'Studio',
        'avatar_license': 'CC0',
    }
    with patch('eventyay.base.services.talkimport.requests.get', **requests_get):
        return import_speaker_records(event, [record], acting_user)


@pytest.mark.django_db
def test_import_keeps_account_name_and_photo_of_existing_speaker(speaker, event, user):
    response = MagicMock(is_redirect=False)
    response.iter_content.return_value = iter([_png_bytes('green', side=600)])
    account_photo = speaker.avatar.name
    with scopes_disabled():
        newcomer = User.objects.create_user(email='newcomer@example.com', password='x', fullname='Account Name')

    result = _import_with_photo_url(event, user, newcomer.email, 'Event Name', return_value=response)

    assert result['errors'] == []
    newcomer.refresh_from_db()
    speaker.refresh_from_db()
    with scope(event=event):
        profile = SpeakerProfile.objects.get(user=newcomer, event=event)
    assert (profile.display_name, profile.photo_source, profile.photo_license) == ('Event Name', 'Studio', 'CC0')
    assert profile.has_own_photo
    assert newcomer.fullname == 'Account Name'
    assert not newcomer.avatar
    assert speaker.avatar.name == account_photo


@pytest.mark.django_db
@pytest.mark.parametrize('default_photo', ['cleared', 'account-picture', 'missing'])
def test_speaker_import_uses_csv_photo_only_without_an_account_default(
    event, user, monkeypatch, django_capture_on_commit_callbacks, default_photo
):
    account = User.objects.create_user(email='photo-default@example.com', password='x', fullname='Account Name')
    if default_photo == 'account-picture':
        account.profile_picture.save('account.png', ContentFile(_png_bytes('blue')), save=True)
    elif default_photo == 'missing':
        account.profile_picture = 'profile_pictures/missing.png'
        account.save(update_fields=['profile_picture'])
    else:
        account.default_photo_cleared = True
        account.avatar.save('legacy.png', ContentFile(_png_bytes('red')), save=True)
    monkeypatch.setattr(SpeakerProfile, 'queue_photo_processing', lambda self, **kwargs: None)
    response = MagicMock(is_redirect=False)
    response.iter_content.return_value = iter([_png_bytes('green', side=600)])
    record = {
        'email': account.email,
        'full_name': 'Event Name',
        'biography': 'Bio',
        'avatar_url': 'https://example.com/photo.png',
    }

    with patch('eventyay.base.services.talkimport.requests.get', return_value=response):
        with django_capture_on_commit_callbacks(execute=True):
            result = import_speaker_records(event, [record], user)

    assert result['errors'] == []
    with scope(event=event):
        profile = SpeakerProfile.objects.get(user=account, event=event)
    assert profile.has_own_photo
    with profile.photo.open('rb') as photo:
        with Image.open(photo) as image:
            assert image.getpixel((0, 0)) == ((0, 0, 255) if default_photo == 'account-picture' else (0, 128, 0))


@pytest.mark.django_db
def test_import_keeps_photo_added_during_download(event, user, profile_for):
    profile = profile_for(user, event)

    def finish_download(**kwargs):
        with scope(event=event):
            SpeakerProfile.objects.filter(pk=profile.pk).update(photo='speaker_photos/newer.webp')
        yield _png_bytes('green', side=600)

    response = MagicMock(is_redirect=False)
    response.iter_content.side_effect = finish_download
    result = _import_with_photo_url(event, user, user.email, user.fullname, return_value=response)
    assert result['errors'] == []
    response.iter_content.assert_called_once()
    profile.refresh_from_db()
    assert profile.photo.name == 'speaker_photos/newer.webp'


@pytest.mark.django_db
@pytest.mark.parametrize(
    'chunks',
    (
        [_png_bytes('green', side=120)],
        [b'GIF89a not a supported photo'],
        [b'x' * (10 * 1024 * 1024 + 1)],
    ),
    ids=('too-small', 'unsupported-format', 'too-large'),
)
def test_import_keeps_speaker_row_when_photo_url_is_unusable(event, user, chunks):
    account = User.objects.create_user(email='no-photo@example.com', password='x', fullname='Account Name')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=account, display_name='Old Name')
    response = MagicMock(is_redirect=False)
    response.iter_content.return_value = iter(chunks)

    result = _import_with_photo_url(event, user, account.email, 'Imported Name', return_value=response)

    assert result['errors'] == []
    assert result['skipped'] == 0
    profile.refresh_from_db()
    assert profile.display_name == 'Imported Name'
    assert not profile.has_own_photo


@pytest.mark.django_db
def test_import_invalidates_stale_thumbnails(event, user, profile_for, django_capture_on_commit_callbacks):
    profile = profile_for(user, event)
    with scope(event=event):
        SpeakerProfile.objects.filter(pk=profile.pk).update(
            photo_thumbnail='speaker_photos/old.webp', photo_thumbnail_tiny='speaker_photos/old_tiny.webp'
        )
    response = MagicMock(is_redirect=False)
    response.iter_content.return_value = iter([_png_bytes('green', side=600)])
    with django_capture_on_commit_callbacks(execute=True):
        result = _import_with_photo_url(event, user, user.email, user.fullname, return_value=response)
        assert result['errors'] == []
        profile.refresh_from_db()
        assert profile.photo and not profile.photo_thumbnail and not profile.photo_thumbnail_tiny
    profile.refresh_from_db()
    for thumb in (profile.photo_thumbnail, profile.photo_thumbnail_tiny):
        assert Path(thumb.name).stem.startswith(Path(profile.photo.name).stem)
        assert thumb.storage.exists(thumb.name)


@pytest.mark.django_db
def test_failed_photo_import_does_not_change_another_events_speaker(event, other_event, user):
    with scopes_disabled():
        shared = User.objects.create_user(email='shared@example.com', password='x', fullname='Shared Speaker')
        other_profile = SpeakerProfile.objects.create(user=shared, event=other_event)

    result = _import_with_photo_url(
        event, user, shared.email, 'Shared Speaker', side_effect=requests.exceptions.ConnectionError('down')
    )

    assert result['errors'] == []
    other_profile.user.refresh_from_db()
    assert other_profile.user.external_avatar_url == ''
    assert not other_profile.has_photo


def _submit_proposal_through_wizard(client, event, display_name):
    response = client.get(event.cfp.urls.submit, follow=True)
    info_url = response.redirect_chain[-1][0]
    assert '/info/' in info_url
    response = client.post(
        info_url,
        data={
            'title': 'Wizard talk',
            'content_locale': 'en',
            'abstract': 'Abstract',
            'description': 'Description',
            'notes': '',
            'slot_count': 1,
            'submission_type': event.cfp.default_type.pk,
        },
        follow=True,
    )
    profile_url = response.redirect_chain[-1][0]
    assert '/profile/' in profile_url
    return client.post(profile_url, data={'fullname': display_name, 'biography': 'Bio'})


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('account_name', 'expected_account_name'),
    [('Account Name', 'Account Name'), ('', 'Stage Name')],
)
def test_signed_in_speaker_submits_proposal_through_wizard(client, event, account_name, expected_account_name):
    event.talks_published = True
    event.save(update_fields=['talks_published'])
    speaker = User.objects.create_user(email='wizard@example.com', password='wizardpass123', fullname=account_name)
    client.force_login(speaker)

    response = _submit_proposal_through_wizard(client, event, 'Stage Name')

    assert response.status_code == 302
    with scope(event=event):
        assert Submission.all_objects.filter(event=event, title='Wizard talk', speakers=speaker).exists()
        assert SpeakerProfile.objects.get(user=speaker, event=event).display_name == 'Stage Name'
    speaker.refresh_from_db()
    assert speaker.fullname == expected_account_name
