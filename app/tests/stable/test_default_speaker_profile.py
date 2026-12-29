"""Default speaker profile in account settings and per-event prefill (#7991)."""

import io
from datetime import timedelta

import pytest
from bs4 import BeautifulSoup
from django.contrib import messages
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, transaction
from django.db.models.fields.files import FieldFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django_scopes import scope, scopes_disabled
from PIL import Image

from eventyay.base.models import (
    Event,
    LogEntry,
    Room,
    Schedule,
    SpeakerProfile,
    Submission,
    SubmissionStates,
    SubmissionType,
    TalkSlot,
    User,
)
from eventyay.base.models.profile import copy_image_file
from eventyay.cfp.flow import CfPFlow
from eventyay.cfp.views.user import ProfileView
from eventyay.common.image import create_thumbnail, process_image
from eventyay.person.forms.profile import SpeakerProfileForm
from eventyay.person.tasks import process_user_profile_picture


def _png_bytes(color='red', side=600):
    buffer = io.BytesIO()
    Image.new('RGB', (side, side), color=color).save(buffer, format='PNG')
    return buffer.getvalue()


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
def third_event(organizer):
    now = timezone.now()
    return Event.objects.create(
        organizer=organizer,
        name='Third Event',
        slug='thirdevent',
        date_from=now + timedelta(days=90),
        date_to=now + timedelta(days=92),
        currency='USD',
        locale='en',
        email='third@example.com',
    )


@pytest.fixture
def user_with_defaults(user):
    user.fullname = 'Ana Speaker'
    user.default_biography = '<p>Default speaker biography</p>'
    user.default_job_title = 'Staff Engineer'
    user.default_organization = 'Open Org'
    user.save()
    user.profile_picture.save('default_pic.png', ContentFile(_png_bytes('green', side=600)), save=True)
    return user


@pytest.fixture
def profile_for(django_capture_on_commit_callbacks):
    def _get(user, event):
        with scopes_disabled(), django_capture_on_commit_callbacks(execute=True):
            profile = user.event_profile(event)
        profile.refresh_from_db()
        return profile

    return _get


def open_cfp(event):
    with scope(event=event):
        event.is_public = True
        event.talks_published = True
        event.feature_flags['use_tracks'] = False
        event.save()
        submission_type, _ = SubmissionType.objects.get_or_create(event=event, defaults={'name': 'Talk'})
    return submission_type


def start_wizard_submission(client, event, submission_type, title):
    """Complete the info step of the CfP wizard and return the profile step URL."""
    start_url = reverse('cfp:event.submit', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    redirect_resp = client.get(start_url)
    assert redirect_resp.status_code == 302
    post_info = client.post(
        redirect_resp['Location'],
        {
            'title': title,
            'submission_type': submission_type.pk,
            'abstract': 'A talk abstract.',
            'content_locale': 'en',
            'action': 'submit',
        },
    )
    assert post_info.status_code == 302
    return post_info['Location']


def set_account_thumbnails(user):
    for field in (user.profile_picture_thumbnail, user.profile_picture_thumbnail_tiny):
        field.save('old.webp', ContentFile(_png_bytes()), save=False)
    user.save(update_fields=['profile_picture_thumbnail', 'profile_picture_thumbnail_tiny'])
    return [user.profile_picture_thumbnail.name, user.profile_picture_thumbnail_tiny.name]


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_account_settings_saves_and_clears_default_speaker_profile(authenticated_client, user):
    url = reverse('eventyay_common:account.general')
    get_response = authenticated_client.get(url)
    assert get_response.status_code == 200
    doc = BeautifulSoup(get_response.content, 'lxml')
    public_url = reverse('presale:speaker.public', kwargs={'code': user.code})
    assert not doc.select_one('[name=public_speaker_page]').has_attr('checked')
    assert authenticated_client.get(public_url).status_code == 404
    for field_name in ('profile_picture', 'default_job_title', 'default_organization', 'default_biography'):
        assert doc.find(attrs={'name': field_name}) is not None

    save_response = authenticated_client.post(
        url,
        {
            'fullname': 'Ana Speaker',
            'speaker_defaults_snapshot': doc.find(attrs={'name': 'speaker_defaults_snapshot'})['value'],
            'public_speaker_page': 'on',
            'default_job_title': 'Principal Engineer',
            'default_organization': 'FOSSASIA',
            'default_biography': '<p>Writes open source tools.</p>',
            'locale': 'en',
            'timezone': 'UTC',
        },
        follow=True,
    )
    assert save_response.status_code == 200
    user.refresh_from_db()
    assert user.public_speaker_page
    assert public_url in save_response.content.decode()
    assert authenticated_client.get(public_url).status_code == 200
    assert user.default_job_title == 'Principal Engineer'
    assert user.default_organization == 'FOSSASIA'
    assert user.default_biography == '<p>Writes open source tools.</p>'
    log = LogEntry.objects.filter(user=user, action_type='eventyay.user.settings.changed').latest('pk')
    assert log.parsed_data['default_biography'] is True
    assert log.parsed_data['default_job_title'] is True
    assert log.parsed_data['default_organization'] is True
    assert 'speaker_defaults_snapshot' not in log.parsed_data

    clear_snapshot = authenticated_client.get(url).context['form']['speaker_defaults_snapshot'].value()
    clear_response = authenticated_client.post(
        url,
        {
            'fullname': 'Ana Speaker',
            'speaker_defaults_snapshot': clear_snapshot,
            'default_job_title': '',
            'default_organization': '',
            'default_biography': '<p></p>',
            'locale': 'en',
            'timezone': 'UTC',
        },
        follow=True,
    )
    assert clear_response.status_code == 200
    user.refresh_from_db()
    assert not user.default_job_title
    assert not user.default_organization
    assert not user.default_biography
    assert authenticated_client.get(public_url).status_code == 404


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_account_settings_detects_defaults_changed_while_form_was_open(authenticated_client, user_with_defaults):
    url = reverse('eventyay_common:account.general')
    old_form = authenticated_client.get(url).context['form']
    User.objects.filter(pk=user_with_defaults.pk).update(default_job_title='Saved from the event')

    response = authenticated_client.post(
        url,
        {
            'fullname': 'Ana Speaker',
            'locale': 'en',
            'timezone': 'UTC',
            'default_job_title': old_form['default_job_title'].value(),
            'speaker_defaults_snapshot': old_form['speaker_defaults_snapshot'].value(),
        },
    )

    user_with_defaults.refresh_from_db()
    assert user_with_defaults.default_job_title == 'Saved from the event'
    assert 'Your speaker defaults changed while this form was open.' in response.context['form'].non_field_errors()[0]
    refreshed_form = response.context['form']
    assert refreshed_form['default_job_title'].value() == 'Saved from the event'
    assert refreshed_form['speaker_defaults_snapshot'].value() != old_form['speaker_defaults_snapshot'].value()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('action', ['replace', 'clear', 'rollback'])
def test_account_picture_cleanup_does_not_need_a_worker(
    authenticated_client, user_with_defaults, monkeypatch, django_capture_on_commit_callbacks, action
):
    monkeypatch.setattr(User, '_set_cache_version_sync', lambda self: None)
    monkeypatch.setattr(User, 'queue_profile_picture_processing', lambda self: None)
    monkeypatch.setattr('eventyay.common.tasks.task_cleanup_file.apply_async', lambda **kwargs: None)
    old_photo_name = user_with_defaults.profile_picture.name
    old_thumbnails = set_account_thumbnails(user_with_defaults)
    stale_user = User.objects.get(pk=user_with_defaults.pk)
    old_files = [old_photo_name, *old_thumbnails]
    data = {'fullname': 'Ana Speaker', 'locale': 'en', 'timezone': 'UTC'}
    if action == 'replace':
        data['profile_picture'] = SimpleUploadedFile('updated.png', _png_bytes('yellow'), content_type='image/png')
    else:
        data['clear_profile_picture'] = 'on'

    with django_capture_on_commit_callbacks(execute=True):
        with transaction.atomic():
            response = authenticated_client.post(reverse('eventyay_common:account.general'), data)
            assert all(default_storage.exists(name) for name in old_files)
            if action == 'rollback':
                transaction.set_rollback(True)
    assert response.status_code == 302

    user_with_defaults.refresh_from_db()
    if action == 'rollback':
        assert user_with_defaults.profile_picture.name == old_photo_name
        assert all(default_storage.exists(name) for name in old_files)
        return

    assert not any(default_storage.exists(name) for name in old_files)
    assert not user_with_defaults.profile_picture_thumbnail
    assert not user_with_defaults.profile_picture_thumbnail_tiny
    assert user_with_defaults.default_job_title == 'Staff Engineer'
    if action == 'replace':
        assert user_with_defaults.profile_picture.name != old_photo_name
        assert default_storage.exists(user_with_defaults.profile_picture.name)
    else:
        assert not user_with_defaults.profile_picture

    stale_user.notifications_send = not stale_user.notifications_send
    with django_capture_on_commit_callbacks(execute=True):
        stale_user.save()
    user_with_defaults.refresh_from_db()
    assert user_with_defaults.notifications_send == stale_user.notifications_send
    assert user_with_defaults.default_photo_cleared == (action == 'clear')
    assert user_with_defaults.profile_picture.name != old_photo_name
    if action == 'replace':
        assert default_storage.exists(user_with_defaults.profile_picture.name)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_account_can_clear_legacy_default_photo_without_deleting_avatar(authenticated_client, user):
    user.avatar.save('legacy.png', ContentFile(_png_bytes('red')), save=True)
    avatar_name = user.avatar.name
    url = reverse('eventyay_common:account.general')
    doc = BeautifulSoup(authenticated_client.get(url).content, 'lxml')
    assert doc.select_one('.user-avatar-preview img')['src'] == user.default_speaker_photo_url
    assert doc.select_one('[name=clear_profile_picture]')

    response = authenticated_client.post(
        url, {'fullname': user.fullname, 'locale': 'en', 'timezone': 'UTC', 'clear_profile_picture': 'on'}
    )
    assert response.status_code == 302
    user.refresh_from_db()
    assert user.default_photo_cleared and not user.default_speaker_photo
    assert user.avatar.name == avatar_name
    assert user.avatar.storage.exists(avatar_name)
    doc = BeautifulSoup(authenticated_client.get(url).content, 'lxml')
    assert not doc.select_one('[name=clear_profile_picture]')


@pytest.mark.django_db
def test_new_event_form_prefills_from_defaults_and_copies_photo_file(
    user_with_defaults, event, django_capture_on_commit_callbacks
):
    with scope(event=event), django_capture_on_commit_callbacks(execute=True):
        form = SpeakerProfileForm(
            event=event,
            user=user_with_defaults,
            with_email=False,
            allow_save_as_default=True,
        )
    profile = form.instance
    profile.refresh_from_db()

    assert form.fields['fullname'].initial == 'Ana Speaker'
    assert form.initial['biography'] == '<p>Default speaker biography</p>'
    assert form.initial['job_title'] == 'Staff Engineer'
    assert form.initial['organization'] == 'Open Org'
    assert 'save_as_default' in form.fields
    assert form.fields['save_as_default'].initial is False
    assert profile.photo.name
    assert profile.photo.name != user_with_defaults.profile_picture.name
    assert default_storage.exists(profile.photo.name)
    assert default_storage.exists(user_with_defaults.profile_picture.name)
    with profile.photo.open('rb') as copied, Image.open(copied) as image:
        assert image.format == 'WEBP'
        assert image.size == (600, 600)

    # Re-opening the form previews the copied event photo rather than the account file.
    with scope(event=event):
        second_form = SpeakerProfileForm(
            event=event,
            user=user_with_defaults,
            with_email=False,
            allow_save_as_default=True,
        )
        assert second_form.fields['avatar'].initial.name == profile.photo.name
        assert profile.photo.name.rsplit('/', 1)[-1].rsplit('.', 1)[0] in second_form.avatar_preview_url

    # Deleting the event profile keeps the account default photo intact.
    event_photo_name = profile.photo.name
    with scopes_disabled(), django_capture_on_commit_callbacks(execute=True):
        profile.delete()
    assert not default_storage.exists(event_photo_name)
    assert default_storage.exists(user_with_defaults.profile_picture.name)


@pytest.mark.django_db
def test_profile_picture_takes_precedence_over_legacy_avatar(user, event, profile_for):
    legacy_bytes = _png_bytes('red')
    default_bytes = _png_bytes('blue')
    user.avatar.save('legacy.png', ContentFile(legacy_bytes), save=True)
    user.profile_picture.save('account.png', ContentFile(default_bytes), save=True)

    profile = profile_for(user, event)
    assert profile.photo.name
    assert profile.photo.name != user.profile_picture.name
    with profile.photo.open('rb') as fh, Image.open(fh) as image:
        assert image.convert('RGB').getpixel((0, 0)) == (0, 0, 255)


@pytest.mark.django_db
def test_changing_account_defaults_later_does_not_change_existing_event_profile(
    authenticated_client, user_with_defaults, event, profile_for
):
    profile = profile_for(user_with_defaults, event)
    original_photo_name = profile.photo.name
    with profile.photo.open('rb') as fh:
        original_photo_bytes = fh.read()

    url = reverse('eventyay_common:account.general')
    snapshot = authenticated_client.get(url).context['form']['speaker_defaults_snapshot'].value()
    response = authenticated_client.post(
        url,
        {
            'fullname': 'Renamed Account',
            'speaker_defaults_snapshot': snapshot,
            'default_job_title': 'New Title',
            'default_organization': 'New Org',
            'default_biography': '<p>New default bio</p>',
            'profile_picture': SimpleUploadedFile('updated.png', _png_bytes('yellow'), content_type='image/png'),
            'locale': 'en',
            'timezone': 'UTC',
        },
        follow=True,
    )
    assert response.status_code == 200

    profile.refresh_from_db()
    assert profile.display_name == 'Ana Speaker'
    assert profile.job_title == 'Staff Engineer'
    assert profile.organization == 'Open Org'
    assert profile.biography == '<p>Default speaker biography</p>'
    assert profile.photo.name == original_photo_name
    with profile.photo.open('rb') as fh:
        assert fh.read() == original_photo_bytes


@pytest.mark.django_db
def test_editing_one_event_without_checkbox_leaves_defaults_and_other_event_unchanged(
    user_with_defaults, event, other_event, profile_for, django_capture_on_commit_callbacks
):
    first = profile_for(user_with_defaults, event)
    second = profile_for(user_with_defaults, other_event)
    default_photo_name = user_with_defaults.profile_picture.name
    second_photo_name = second.photo.name

    with scope(event=event), django_capture_on_commit_callbacks(execute=True):
        form = SpeakerProfileForm(
            data={
                'fullname': 'Event A Name',
                'biography': '<p>Event A bio</p>',
                'job_title': 'Keynote Speaker',
                'organization': 'Event A Org',
            },
            files={
                'avatar': SimpleUploadedFile('event_a.png', _png_bytes('purple', side=600), content_type='image/png'),
            },
            event=event,
            user=user_with_defaults,
            with_email=False,
            allow_save_as_default=True,
        )
        assert form.is_valid(), form.errors
        form.save()

    first.refresh_from_db()
    second.refresh_from_db()
    user_with_defaults.refresh_from_db()

    assert first.display_name == 'Event A Name'
    assert first.biography == '<p>Event A bio</p>'
    assert first.job_title == 'Keynote Speaker'
    assert first.organization == 'Event A Org'
    assert first.photo.name != default_photo_name

    assert user_with_defaults.fullname == 'Ana Speaker'
    assert user_with_defaults.default_biography == '<p>Default speaker biography</p>'
    assert user_with_defaults.default_job_title == 'Staff Engineer'
    assert user_with_defaults.default_organization == 'Open Org'
    assert user_with_defaults.profile_picture.name == default_photo_name

    assert second.display_name == 'Ana Speaker'
    assert second.biography == '<p>Default speaker biography</p>'
    assert second.job_title == 'Staff Engineer'
    assert second.organization == 'Open Org'
    assert second.photo.name == second_photo_name


@pytest.mark.django_db
def test_editing_event_with_checkbox_updates_defaults_copies_photo_and_preserves_other_events(
    user_with_defaults, event, other_event, third_event, profile_for, django_capture_on_commit_callbacks, monkeypatch
):
    monkeypatch.setattr('eventyay.base.models.cache.VersionedModel._set_cache_version_sync', lambda self: None)
    first = profile_for(user_with_defaults, event)
    second = profile_for(user_with_defaults, other_event)
    second_photo_name = second.photo.name
    old_account_files = [user_with_defaults.profile_picture.name, *set_account_thumbnails(user_with_defaults)]

    with scope(event=event):
        form = SpeakerProfileForm(
            data={
                'fullname': 'Updated Default Name',
                'biography': '<p>Updated default bio</p>',
                'job_title': 'CTO',
                'organization': 'New Company',
                'save_as_default': 'on',
            },
            files={
                'avatar': SimpleUploadedFile('new_default.png', _png_bytes('orange', side=600), 'image/png'),
            },
            event=event,
            user=user_with_defaults,
            with_email=False,
            allow_save_as_default=True,
        )
        assert form.is_valid(), form.errors
        with django_capture_on_commit_callbacks(execute=True):
            form.save()
            assert all(default_storage.exists(name) for name in old_account_files)

    first.refresh_from_db()
    second.refresh_from_db()
    user_with_defaults.refresh_from_db()

    assert user_with_defaults.fullname == 'Updated Default Name'
    assert user_with_defaults.default_biography == '<p>Updated default bio</p>'
    assert user_with_defaults.default_job_title == 'CTO'
    assert user_with_defaults.default_organization == 'New Company'
    assert user_with_defaults.profile_picture.name
    assert user_with_defaults.profile_picture.name.startswith('profile_pictures/')
    assert user_with_defaults.profile_picture.name != first.photo.name
    assert default_storage.exists(user_with_defaults.profile_picture.name)
    assert not any(default_storage.exists(name) for name in old_account_files)
    assert default_storage.exists(first.photo.name)
    with first.photo.open('rb') as event_fh, user_with_defaults.profile_picture.open('rb') as default_fh:
        assert event_fh.read() == default_fh.read()

    # Existing Event B stays untouched.
    assert second.display_name == 'Ana Speaker'
    assert second.biography == '<p>Default speaker biography</p>'
    assert second.job_title == 'Staff Engineer'
    assert second.organization == 'Open Org'
    assert second.photo.name == second_photo_name

    # A brand-new Event C starts from the updated defaults with its own copied photo.
    third = profile_for(user_with_defaults, third_event)
    assert third.display_name == 'Updated Default Name'
    assert third.biography == '<p>Updated default bio</p>'
    assert third.job_title == 'CTO'
    assert third.organization == 'New Company'
    assert third.photo.name
    assert third.photo.name not in {first.photo.name, user_with_defaults.profile_picture.name}


@pytest.mark.django_db
def test_clearing_photo_with_checkbox_clears_default_profile_picture(
    user_with_defaults, event, profile_for, django_capture_on_commit_callbacks, monkeypatch
):
    monkeypatch.setattr('eventyay.base.models.cache.VersionedModel._set_cache_version_sync', lambda self: None)
    profile = profile_for(user_with_defaults, event)
    assert profile.has_own_photo
    assert user_with_defaults.has_profile_picture
    old_account_files = [user_with_defaults.profile_picture.name, *set_account_thumbnails(user_with_defaults)]

    with scope(event=event):
        form = SpeakerProfileForm(
            data={
                'fullname': 'Ana Speaker',
                'biography': '<p>Bio</p>',
                'avatar-clear': 'on',
                'save_as_default': 'on',
            },
            event=event,
            user=user_with_defaults,
            with_email=False,
            allow_save_as_default=True,
        )
        assert form.is_valid(), form.errors
        with django_capture_on_commit_callbacks(execute=True):
            form.save()
            assert all(default_storage.exists(name) for name in old_account_files)

    profile.refresh_from_db()
    user_with_defaults.refresh_from_db()
    assert not profile.photo
    assert not user_with_defaults.profile_picture
    assert not any(default_storage.exists(name) for name in old_account_files)


@pytest.mark.django_db
def test_removed_profile_is_never_refilled_from_defaults(
    user_with_defaults, event, other_event, profile_for, django_capture_on_commit_callbacks
):
    # Creating a profile with removed_at already set never copies defaults or photo.
    with scopes_disabled(), django_capture_on_commit_callbacks(execute=True):
        created_removed = SpeakerProfile.objects.create(
            user=user_with_defaults,
            event=event,
            removed_at=timezone.now(),
        )
    created_removed.refresh_from_db()
    assert not created_removed.display_name
    assert not created_removed.biography
    assert not created_removed.job_title
    assert not created_removed.organization
    assert not created_removed.photo

    # Existing profile cleared and marked removed_at stays empty in the form and direct copy calls.
    profile = profile_for(user_with_defaults, other_event)
    profile.display_name = ''
    profile.biography = ''
    profile.job_title = ''
    profile.organization = ''
    profile.photo = None
    profile.removed_at = timezone.now()
    with scope(event=other_event):
        profile.save()
        profile.copy_from_user()
        profile.copy_photo_from_user(user_with_defaults.profile_picture.name, 'profile_picture')
        form = SpeakerProfileForm(
            event=other_event,
            user=user_with_defaults,
            with_email=False,
            allow_save_as_default=True,
        )

    assert not form.fields['fullname'].initial
    assert not form.initial.get('biography')
    assert not form.initial.get('job_title')
    assert not form.initial.get('organization')
    assert form.fields['avatar'].initial is None
    assert form.avatar_preview_url == ''
    profile.refresh_from_db()
    assert not profile.photo


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_removed_speaker_cannot_restore_details_from_profile_page(
    authenticated_client, user_with_defaults, event
):
    open_cfp(event)
    with scope(event=event):
        profile = SpeakerProfile.objects.create(user=user_with_defaults, event=event, removed_at=timezone.now())
    response = authenticated_client.post(
        reverse('cfp:event.user.view', kwargs={'organizer': event.organizer.slug, 'event': event.slug}),
        {
            'form': 'profile',
            'fullname': 'Restored Name',
            'biography': '<p>Restored details</p>',
            'save_as_default': 'on',
        },
    )

    assert response.status_code == 200
    assert 'Your speaker profile was removed and can no longer be edited.' in response.content.decode()
    profile.refresh_from_db()
    user_with_defaults.refresh_from_db()
    assert profile.removed_at
    assert not profile.display_name
    assert not profile.biography
    assert user_with_defaults.fullname == 'Ana Speaker'
    assert user_with_defaults.default_biography == '<p>Default speaker biography</p>'


@pytest.mark.django_db
def test_save_as_default_checkbox_not_exposed_on_orga_form_or_cfp_editor(user_with_defaults, event):
    with scope(event=event):
        orga_form = SpeakerProfileForm(event=event, user=user_with_defaults, allow_no_email=True)
        assert 'save_as_default' not in orga_form.fields
        assert 'use_default_profile_photo' not in orga_form.fields

        editor_steps = CfPFlow(event).get_editor_config()
    profile_step = next(step for step in editor_steps if step['identifier'] == 'profile')
    editor_field_keys = {field['key'] for field in profile_step['fields']}
    assert 'save_as_default' not in editor_field_keys
    assert 'use_default_profile_photo' not in editor_field_keys


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_cfp_profile_view_prefills_and_honors_save_as_default_checkbox(
    authenticated_client, user_with_defaults, event
):
    with scope(event=event):
        event.is_public = True
        event.talks_published = True
        event.feature_flags['use_tracks'] = False
        event.save()
        SubmissionType.objects.get_or_create(event=event, defaults={'name': 'Talk'})

    url = f'{event.urls.user}?edit=1'
    get_response = authenticated_client.get(url)
    assert get_response.status_code == 200
    doc = BeautifulSoup(get_response.content, 'lxml')
    checkbox = doc.find('input', attrs={'name': 'save_as_default'})
    assert checkbox is not None
    assert not checkbox.has_attr('checked')
    assert doc.find('input', attrs={'name': 'job_title'})['value'] == 'Staff Engineer'
    assert doc.find('input', attrs={'name': 'organization'})['value'] == 'Open Org'

    post_response = authenticated_client.post(
        url,
        {
            'form': 'profile',
            'fullname': 'Ana Speaker',
            'biography': '<p>Updated via profile view</p>',
            'job_title': 'Lead Architect',
            'organization': 'Eventyay',
            'save_as_default': 'on',
        },
        follow=True,
    )
    assert post_response.status_code == 200
    user_with_defaults.refresh_from_db()
    assert user_with_defaults.default_biography == '<p>Updated via profile view</p>'
    assert user_with_defaults.default_job_title == 'Lead Architect'
    assert user_with_defaults.default_organization == 'Eventyay'


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_cfp_profile_can_copy_replace_and_delete_the_event_photo(
    authenticated_client, user_with_defaults, event, other_event, profile_for, monkeypatch
):
    open_cfp(event)
    profile = profile_for(user_with_defaults, event)
    other_profile = profile_for(user_with_defaults, other_event)
    other_photo_name = other_profile.photo.name
    account_photo_name = user_with_defaults.profile_picture.name
    monkeypatch.setattr(SpeakerProfile, 'queue_photo_processing', lambda self, **kwargs: None)

    url = f'{event.urls.user}?edit=1'
    base_data = {'form': 'profile', 'fullname': 'Ana Speaker', 'biography': '<p>Speaker bio</p>'}
    response = authenticated_client.get(url)
    doc = BeautifulSoup(response.content, 'lxml')
    checkbox = doc.find('input', attrs={'name': 'use_default_profile_photo'})
    assert checkbox is not None and not checkbox.has_attr('checked')
    label = doc.find('label', attrs={'for': checkbox['id']})
    assert label.get_text(strip=True) == 'Use default profile photo'
    help_text = doc.find(id=checkbox['aria-describedby'])
    assert help_text == checkbox.parent.find_next_sibling('small')
    assert help_text.get_text(strip=True) == 'Copy your account photo to this event when you save.'
    controls = doc.select_one('[data-event-photo-controls]')
    dialog = controls.select_one('dialog.speaker-crop')
    assert dialog.find(id=dialog['aria-labelledby']).get_text(strip=True) == 'Crop Image'
    assert dialog.select_one('.modal-header button[data-cancel][aria-label="Close"]')
    assert dialog.select_one('.modal-footer .btn-secondary[data-cancel]')
    assert dialog.select_one('.modal-footer .btn-primary[data-apply]')
    assert dialog.select_one('.speaker-crop-preview')
    zoom = dialog.select_one('input[type="range"]')
    assert dialog.find('label', attrs={'for': zoom['id']}).get_text(strip=True) == 'Zoom'
    assert controls.select_one('label[for="id_avatar"]')
    assert controls.select_one('input[name="avatar_crop"]')
    assert controls.select_one('.eventyay-image-replace')
    assert controls.select_one('.eventyay-image-delete')
    assert doc.select_one('[data-default-photo-preview] img')['src'] == user_with_defaults.default_speaker_photo_url

    # A custom upload replaces the event photo when the checkbox is off.
    response = authenticated_client.post(
        url,
        {**base_data, 'avatar': SimpleUploadedFile('custom.png', _png_bytes('red', side=600), 'image/png')},
    )
    assert response.status_code == 302
    profile.refresh_from_db()
    custom_name = profile.photo.name
    with profile.photo.open('rb') as image, user_with_defaults.profile_picture.open('rb') as default:
        assert image.read() != default.read()

    # A checked selection wins over stale upload/delete data and does not rewrite the account photo.
    response = authenticated_client.post(
        url,
        {
            **base_data,
            'use_default_profile_photo': 'on',
            'save_as_default': 'on',
            'avatar-clear': 'on',
            'avatar': SimpleUploadedFile('ignored.png', _png_bytes('blue'), content_type='image/png'),
        },
    )
    assert response.status_code == 302
    profile.refresh_from_db()
    user_with_defaults.refresh_from_db()
    assert profile.photo.name not in (account_photo_name, custom_name)
    assert user_with_defaults.profile_picture.name == account_photo_name
    with profile.photo.open('rb') as image, user_with_defaults.profile_picture.open('rb') as default:
        assert Image.open(image).size == (600, 600)
        assert default.read() == _png_bytes('green', side=600)

    # Delete affects the event copy only.
    response = authenticated_client.post(url, {**base_data, 'avatar-clear': 'on'})
    assert response.status_code == 302
    profile.refresh_from_db()
    other_profile.refresh_from_db()
    assert not profile.photo
    assert other_profile.photo.name == other_photo_name
    assert default_storage.exists(account_photo_name)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('size', [(16, 16), (900, 1600)])
def test_cfp_account_photo_validation(authenticated_client, user_with_defaults, event, profile_for, size):
    open_cfp(event)
    profile = profile_for(user_with_defaults, event)
    original = profile.photo.name
    assert original
    data = io.BytesIO()
    Image.new('RGB', size, 'blue').save(data, 'PNG')
    user_with_defaults.profile_picture.save('account.png', ContentFile(data.getvalue()))
    account_name = user_with_defaults.profile_picture.name
    url = reverse('cfp:event.user.view', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    response = authenticated_client.post(
        url, {'form': 'profile', 'fullname': 'Ana Speaker', 'biography': 'Bio', 'use_default_profile_photo': 'on'}
    )
    profile.refresh_from_db()
    user_with_defaults.refresh_from_db()
    assert user_with_defaults.profile_picture.name == account_name
    with user_with_defaults.profile_picture.open('rb') as account:
        assert account.read() == data.getvalue()
    if size == (16, 16):
        assert '16 × 16' in response.content.decode()
        assert profile.photo.name == original
        assert default_storage.exists(original)
    else:
        assert response.status_code == 302
        assert profile.photo.name not in (original, account_name)
        with Image.open(profile.photo) as photo:
            assert photo.size == (900, 900)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_cfp_wizard_keeps_selected_crop(authenticated_client, user_with_defaults, event):
    url = start_wizard_submission(authenticated_client, event, open_cfp(event), 'Cropped photo')
    data = {'fullname': 'Ana Speaker', 'biography': '<p>Bio</p>', 'action': 'submit'}
    invalid = authenticated_client.post(
        url, {**data, 'avatar': SimpleUploadedFile('small.png', _png_bytes(side=599))}
    )
    assert '599 \xd7 599' in invalid.content.decode()
    portrait = Image.new('RGB', (900, 1600), 'red')
    portrait.paste('blue', (100, 20, 840, 760))
    image = io.BytesIO()
    portrait.save(image, 'PNG')
    response = authenticated_client.post(
        url,
        {
            **data,
            'avatar': SimpleUploadedFile('portrait.png', image.getvalue(), 'image/png'),
            'avatar_crop': '{"x":100,"y":20,"width":740,"height":740}',
        },
        follow=True,
    )
    assert response.status_code == 200
    with scope(event=event):
        profile = SpeakerProfile.objects.get(user=user_with_defaults, event=event)
        with Image.open(profile.photo) as photo:
            assert photo.size == (740, 740)
            assert photo.getextrema() == ((0, 0), (0, 0), (255, 255))


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_cfp_wizard_can_use_default_photo_for_a_required_speaker_photo(
    authenticated_client, user_with_defaults, event, profile_for, monkeypatch
):
    submission_type = open_cfp(event)
    with scope(event=event):
        event.cfp.fields['avatar']['visibility'] = 'required'
        event.cfp.fields['avatar_source']['visibility'] = 'required'
        event.cfp.save(update_fields=['fields'])
    profile = profile_for(user_with_defaults, event)
    with scope(event=event):
        SpeakerProfile.objects.filter(pk=profile.pk).update(photo=None)
    monkeypatch.setattr(SpeakerProfile, 'queue_photo_processing', lambda self, **kwargs: None)

    url = start_wizard_submission(authenticated_client, event, submission_type, 'Talk with the default photo')
    doc = BeautifulSoup(authenticated_client.get(url).content, 'lxml')
    assert doc.find('input', attrs={'name': 'use_default_profile_photo'})
    data = {
        'fullname': 'Ana Speaker',
        'biography': '<p>Speaker bio</p>',
        'avatar_source': 'The speaker',
        'use_default_profile_photo': 'on',
        'action': 'submit',
    }
    with monkeypatch.context() as patch:
        def fail_save(*args, **kwargs):
            raise OSError

        patch.setattr(profile.photo.storage, 'save', fail_save)
        failed = authenticated_client.post(url, data, follow=True)
    assert failed.redirect_chain[-1][0].endswith('/profile/')
    assert 'The default profile photo could not be copied.' in failed.content.decode()
    with scope(event=event):
        assert not Submission.objects.filter(event=event, title='Talk with the default photo').exists()

    response = authenticated_client.post(url, data, follow=True)

    assert response.status_code == 200
    with scope(event=event):
        assert Submission.objects.filter(event=event, title='Talk with the default photo').exists()
    profile.refresh_from_db()
    assert profile.photo.name and profile.photo.name != user_with_defaults.profile_picture.name
    assert profile.photo_source == 'The speaker'
    with profile.photo.open('rb') as image, user_with_defaults.profile_picture.open('rb') as default:
        assert Image.open(image).size == (600, 600)
        assert default.read() == _png_bytes('green', side=600)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_cfp_submission_wizard_prefills_from_defaults_across_two_events(
    authenticated_client, user_with_defaults, event, other_event
):
    submission_types = {target_event.pk: open_cfp(target_event) for target_event in (event, other_event)}

    def start_submission(target_event, title):
        return start_wizard_submission(authenticated_client, target_event, submission_types[target_event.pk], title)

    # Event A: profile step is prefilled from account defaults; edit job_title without saving as default.
    event_a_profile_url = start_submission(event, 'Talk at Event A')
    event_a_get = authenticated_client.get(event_a_profile_url)
    assert event_a_get.status_code == 200
    doc_a = BeautifulSoup(event_a_get.content, 'lxml')
    assert doc_a.find('input', attrs={'name': 'fullname'})['value'] == 'Ana Speaker'
    assert doc_a.find('input', attrs={'name': 'job_title'})['value'] == 'Staff Engineer'
    assert doc_a.find('input', attrs={'name': 'organization'})['value'] == 'Open Org'
    checkbox_a = doc_a.find('input', attrs={'name': 'save_as_default'})
    assert checkbox_a is not None
    assert not checkbox_a.has_attr('checked')

    event_a_submit = authenticated_client.post(
        event_a_profile_url,
        {
            'fullname': 'Ana Speaker',
            'biography': '<p>Event A tailored bio</p>',
            'job_title': 'Guest Speaker',
            'organization': 'Open Org',
            'action': 'submit',
        },
        follow=True,
    )
    assert event_a_submit.status_code == 200

    # Event B: profile step still starts from the untouched account defaults.
    event_b_profile_url = start_submission(other_event, 'Talk at Event B')
    event_b_get = authenticated_client.get(event_b_profile_url)
    assert event_b_get.status_code == 200
    doc_b = BeautifulSoup(event_b_get.content, 'lxml')
    assert doc_b.find('input', attrs={'name': 'job_title'})['value'] == 'Staff Engineer'
    assert doc_b.find('input', attrs={'name': 'organization'})['value'] == 'Open Org'

    with scopes_disabled():
        profile_a = SpeakerProfile.objects.get(event=event, user=user_with_defaults)
        profile_b = SpeakerProfile.objects.get(event=other_event, user=user_with_defaults)
    assert profile_a.job_title == 'Guest Speaker'
    assert profile_a.biography == '<p>Event A tailored bio</p>'
    assert profile_b.job_title == 'Staff Engineer'
    assert profile_b.biography == '<p>Default speaker biography</p>'


@pytest.mark.django_db
def test_save_default_profile_cleans_up_copied_photo_on_database_error(
    user_with_defaults, event, profile_for, monkeypatch, media_root
):
    profile_for(user_with_defaults, event)
    original_name = user_with_defaults.profile_picture.name

    with scope(event=event):
        form = SpeakerProfileForm(
            data={
                'fullname': 'Ana Speaker',
                'biography': '<p>Bio</p>',
                'save_as_default': 'on',
            },
            files={'avatar': SimpleUploadedFile('fail.png', _png_bytes('cyan', side=600), content_type='image/png')},
            event=event,
            user=user_with_defaults,
            with_email=False,
            allow_save_as_default=True,
        )
        assert form.is_valid(), form.errors

        def fail_user_save(self, *args, **kwargs):
            raise DatabaseError('simulated user save failure')

        monkeypatch.setattr(type(user_with_defaults), 'save', fail_user_save)
        with pytest.raises(DatabaseError):
            form.save()
    # The test transaction encloses the save, so the enclosing owner undoes the copy.
    form.rollback_default_photo()

    assert user_with_defaults.profile_picture.name == original_name
    pic_files = list((media_root / 'profile_pictures').rglob('*.*'))
    assert len(pic_files) == 1
    assert pic_files[0].name == original_name.rsplit('/', 1)[-1]


@pytest.mark.django_db
def test_rollback_keeps_default_photo_copy_used_by_committed_account(user_with_defaults, event, profile_for):
    profile_for(user_with_defaults, event)
    with scope(event=event):
        form = SpeakerProfileForm(
            data={'fullname': 'Ana Speaker', 'biography': '<p>Bio</p>', 'save_as_default': 'on'},
            files={'avatar': SimpleUploadedFile('kept.png', _png_bytes('olive', side=600), content_type='image/png')},
            event=event,
            user=user_with_defaults,
            with_email=False,
            allow_save_as_default=True,
        )
        assert form.is_valid(), form.errors
        form.save()
    user_with_defaults.refresh_from_db()
    copied_name = user_with_defaults.profile_picture.name

    # As if the row committed and a post-commit callback then raised out of the atomic block.
    form.rollback_default_photo()

    user_with_defaults.refresh_from_db()
    assert user_with_defaults.profile_picture.name == copied_name
    assert default_storage.exists(copied_name)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('use_account_photo', [False, True], ids=['copy-to-account', 'copy-to-event'])
def test_wizard_rollback_after_profile_step_removes_copied_default_photo(
    authenticated_client, user_with_defaults, event, monkeypatch, use_account_photo
):
    submission_type = open_cfp(event)
    original_name = user_with_defaults.profile_picture.name
    copied = []

    target_field = 'photo' if use_account_photo else 'profile_picture'
    save = FieldFile.save

    def recording_save(field_file, *args, **kwargs):
        save(field_file, *args, **kwargs)
        if field_file.field.name == target_field:
            copied.append(field_file.name)

    def fail_mails(self, person):
        raise RuntimeError('mail step failed')

    monkeypatch.setattr(FieldFile, 'save', recording_save)
    monkeypatch.setattr(Submission, 'send_initial_mails', fail_mails)

    profile_url = start_wizard_submission(authenticated_client, event, submission_type, 'Rolled back talk')
    photo_selection = (
        {'use_default_profile_photo': 'on'}
        if use_account_photo
        else {
            'avatar': SimpleUploadedFile('wizard.png', _png_bytes('navy', side=600), content_type='image/png'),
            'save_as_default': 'on',
        }
    )
    with pytest.raises(RuntimeError, match='mail step failed'):
        authenticated_client.post(
            profile_url,
            {
                'fullname': 'Ana Speaker',
                'biography': '<p>Bio</p>',
                'action': 'submit',
                **photo_selection,
            },
        )

    assert copied
    assert not any(default_storage.exists(name) for name in copied)
    user_with_defaults.refresh_from_db()
    assert user_with_defaults.profile_picture.name == original_name
    assert default_storage.exists(original_name)


@pytest.mark.django_db
def test_profile_picture_does_not_inherit_legacy_avatar_source_or_license(user, event, other_event, profile_for):
    user.avatar_source = 'Legacy Photographer'
    user.avatar_license = 'CC-BY-4.0'
    user.save()
    user.avatar.save('legacy.png', ContentFile(_png_bytes('red')), save=True)

    # Without profile_picture, legacy avatar attribution is inherited.
    legacy_profile = profile_for(user, event)
    assert legacy_profile.photo_source == 'Legacy Photographer'
    assert legacy_profile.photo_license == 'CC-BY-4.0'

    # Once profile_picture is set, new profiles copy profile_picture without legacy avatar attribution.
    user.profile_picture.save('account.png', ContentFile(_png_bytes('blue')), save=True)
    new_profile = profile_for(user, other_event)
    assert new_profile.photo.name
    assert not new_profile.photo_source
    assert not new_profile.photo_license


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_save_as_default_and_account_settings_preserve_empty_display_names_on_other_events(
    authenticated_client, user_with_defaults, event, other_event, third_event, profile_for
):
    profile_for(user_with_defaults, event)
    with scopes_disabled():
        SpeakerProfile.objects.bulk_create([
            SpeakerProfile(user=user_with_defaults, event=other_event, display_name=''),
            SpeakerProfile(
                user=user_with_defaults,
                event=third_event,
                display_name='',
                removed_at=timezone.now(),
            ),
        ])
        other_profile = SpeakerProfile.objects.get(user=user_with_defaults, event=other_event)
        removed_profile = SpeakerProfile.objects.get(user=user_with_defaults, event=third_event)
    assert other_profile.get_display_name() == 'Ana Speaker'

    # Updating fullname via save_as_default pins other_profile to 'Ana Speaker' and leaves removed_profile empty.
    with scope(event=event):
        form = SpeakerProfileForm(
            data={
                'fullname': 'Stage Name',
                'biography': '<p>Bio</p>',
                'save_as_default': 'on',
            },
            event=event,
            user=user_with_defaults,
            with_email=False,
            allow_save_as_default=True,
        )
        assert form.is_valid(), form.errors
        form.save()

    user_with_defaults.refresh_from_db()
    other_profile.refresh_from_db()
    removed_profile.refresh_from_db()
    assert user_with_defaults.fullname == 'Stage Name'
    assert other_profile.display_name == 'Ana Speaker'
    assert other_profile.get_display_name() == 'Ana Speaker'
    assert not removed_profile.display_name

    # Also verify changing fullname in Account Settings preserves empty display_name profiles.
    with scopes_disabled():
        other_profile.display_name = None
        other_profile.save(update_fields=['display_name'])
    response = authenticated_client.post(
        reverse('eventyay_common:account.general'),
        {
            'fullname': 'Brand New Account Name',
            'locale': 'en',
            'timezone': 'UTC',
        },
        follow=True,
    )
    assert response.status_code == 200
    user_with_defaults.refresh_from_db()
    other_profile.refresh_from_db()
    assert user_with_defaults.fullname == 'Brand New Account Name'
    assert other_profile.display_name == 'Stage Name'
    assert other_profile.get_display_name() == 'Stage Name'


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_organizer_account_settings_preserves_event_display_names(organizer_client, user_with_defaults, event):
    with scope(event=event):
        profile = SpeakerProfile.objects.create(user=user_with_defaults, event=event)
        SpeakerProfile.objects.filter(pk=profile.pk).update(display_name='')

    response = organizer_client.post(
        reverse('orga:user.view'),
        {'form': 'profile', 'fullname': 'New Account Name', 'locale': 'en'},
    )

    assert response.status_code == 302
    profile.refresh_from_db()
    user_with_defaults.refresh_from_db()
    assert user_with_defaults.fullname == 'New Account Name'
    assert profile.display_name == 'Ana Speaker'


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_profile_view_rollback_deletes_copied_default_photo_and_restores_previous(
    authenticated_client, user_with_defaults, event, profile_for, monkeypatch, media_root
):
    with scope(event=event):
        event.is_public = True
        event.talks_published = True
        event.feature_flags['use_tracks'] = False
        event.save()
        SubmissionType.objects.get_or_create(event=event, defaults={'name': 'Talk'})
    profile_for(user_with_defaults, event)
    original_name = user_with_defaults.profile_picture.name

    def fail_social_links(self, profile):
        raise RuntimeError('social links write failed')

    monkeypatch.setattr(ProfileView, 'save_social_media_formset', fail_social_links)
    url = reverse('cfp:event.user.view', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    with pytest.raises(RuntimeError, match='social links write failed'):
        authenticated_client.post(
            url,
            {
                'form': 'profile',
                'fullname': 'Rolled Back Name',
                'biography': '<p>Rolled back bio</p>',
                'avatar': SimpleUploadedFile('rollback.png', _png_bytes('magenta', side=600), content_type='image/png'),
                'save_as_default': 'on',
            },
        )

    user_with_defaults.refresh_from_db()
    assert user_with_defaults.profile_picture.name == original_name
    pic_files = list((media_root / 'profile_pictures').rglob('*.*'))
    assert len(pic_files) == 1
    assert pic_files[0].name == original_name.rsplit('/', 1)[-1]


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize('storage_error', [False, True], ids=['missing-file', 'storage-error'])
def test_save_default_profile_warns_when_photo_copy_fails_while_saving_text_defaults(
    authenticated_client, user_with_defaults, event, profile_for, monkeypatch, storage_error
):
    with scope(event=event):
        event.is_public = True
        event.talks_published = True
        event.feature_flags['use_tracks'] = False
        event.save()
        SubmissionType.objects.get_or_create(event=event, defaults={'name': 'Talk'})
    profile_for(user_with_defaults, event)
    original_default_photo = user_with_defaults.profile_picture.name
    def fail_copy(source, target):
        if storage_error:
            raise OSError('Photo storage is unavailable')
        return False

    monkeypatch.setattr('eventyay.person.forms.profile.copy_image_file', fail_copy)

    url = reverse('cfp:event.user.view', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    response = authenticated_client.post(
        url,
        {
            'form': 'profile',
            'fullname': 'Ana Speaker',
            'biography': '<p>Saved text bio</p>',
            'job_title': 'Saved Text Title',
            'organization': 'Saved Text Org',
            'save_as_default': 'on',
        },
        follow=True,
    )
    assert response.status_code == 200
    user_with_defaults.refresh_from_db()
    assert user_with_defaults.default_biography == '<p>Saved text bio</p>'
    assert user_with_defaults.default_job_title == 'Saved Text Title'
    assert user_with_defaults.default_organization == 'Saved Text Org'
    assert user_with_defaults.profile_picture.name == original_default_photo

    rendered_messages = [(m.level, str(m)) for m in response.context['messages']]
    assert any(
        level == messages.WARNING and 'speaker photo could not be copied' in text
        for level, text in rendered_messages
    )
    assert not any(level == messages.SUCCESS for level, _ in rendered_messages)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_explicitly_clearing_profile_picture_does_not_fall_back_to_legacy_avatar(
    authenticated_client, user, event, other_event, third_event, profile_for
):
    user.avatar.save('legacy.png', ContentFile(_png_bytes('red')), save=True)
    user.profile_picture.save('account.png', ContentFile(_png_bytes('blue')), save=True)

    # Clear default photo via SpeakerProfileForm with save_as_default checked.
    profile_for(user, event)
    with scope(event=event):
        form = SpeakerProfileForm(
            data={
                'fullname': 'Test User',
                'biography': '<p>Bio</p>',
                'avatar-clear': 'on',
                'save_as_default': 'on',
            },
            event=event,
            user=user,
            with_email=False,
            allow_save_as_default=True,
        )
        assert form.is_valid(), form.errors
        form.save()

    user.refresh_from_db()
    assert not user.profile_picture
    assert user.default_photo_cleared is True
    assert user.default_speaker_photo is None
    assert user.default_speaker_photo_url == ''

    # A new event must NOT resurrect the legacy user.avatar.
    second_profile = profile_for(user, other_event)
    assert not second_profile.photo

    # Uploading a new profile_picture in Account Settings re-enables default photo copying.
    upload_resp = authenticated_client.post(
        reverse('eventyay_common:account.general'),
        {
            'fullname': 'Test User',
            'profile_picture': SimpleUploadedFile('fresh.png', _png_bytes('green'), content_type='image/png'),
            'locale': 'en',
            'timezone': 'UTC',
        },
        follow=True,
    )
    assert upload_resp.status_code == 200
    user.refresh_from_db()
    assert user.default_photo_cleared is False
    assert user.has_profile_picture

    # Clearing profile_picture in Account Settings persists the explicit clear state too.
    clear_resp = authenticated_client.post(
        reverse('eventyay_common:account.general'),
        {
            'fullname': 'Test User',
            'clear_profile_picture': 'on',
            'locale': 'en',
            'timezone': 'UTC',
        },
        follow=True,
    )
    assert clear_resp.status_code == 200
    user.refresh_from_db()
    assert not user.profile_picture
    assert user.default_photo_cleared is True

    third_profile = profile_for(user, third_event)
    assert not third_profile.photo


@pytest.mark.django_db
def test_process_user_profile_picture_updates_thumbnails_conditionally_without_overwriting_edits(
    user, monkeypatch
):
    user.fullname = 'Initial Name'
    user.default_job_title = 'Initial Title'
    user.save()
    user.profile_picture.save('initial.png', ContentFile(_png_bytes('blue')), save=True)

    # Part A: Concurrent account text edit during thumbnail generation must be preserved.
    real_create_thumbnail = create_thumbnail
    edited = False

    def create_thumbnail_with_concurrent_edit(image, size, *, save=True):
        nonlocal edited
        if not edited:
            edited = True
            User.objects.filter(pk=user.pk).update(
                fullname='Concurrent Name',
                default_job_title='Concurrent Title',
            )
        return real_create_thumbnail(image, size, save=save)

    monkeypatch.setattr('eventyay.person.tasks.create_thumbnail', create_thumbnail_with_concurrent_edit)
    process_user_profile_picture(user.pk)

    user.refresh_from_db()
    assert user.fullname == 'Concurrent Name'
    assert user.default_job_title == 'Concurrent Title'
    assert user.profile_picture_thumbnail.name.endswith('.webp')
    assert user.profile_picture_thumbnail_tiny.name.endswith('.webp')

    # Part B: Concurrent replacement of profile_picture prevents stale rename and thumbnail overwrites.
    user.profile_picture.save('stale.png', ContentFile(_png_bytes('red')), save=True)
    user.profile_picture_thumbnail = None
    user.profile_picture_thumbnail_tiny = None
    user.save(update_fields=['profile_picture_thumbnail', 'profile_picture_thumbnail_tiny'])
    stale_name = user.profile_picture.name
    newer_name = default_storage.save('profile_pictures/newer.png', ContentFile(_png_bytes('green')))

    real_process_image = process_image

    def process_image_after_replacement(**kwargs):
        User.objects.filter(pk=user.pk).update(profile_picture=newer_name)
        return real_process_image(**kwargs)

    monkeypatch.setattr('eventyay.person.tasks.create_thumbnail', real_create_thumbnail)
    monkeypatch.setattr('eventyay.person.tasks.process_image', process_image_after_replacement)
    process_user_profile_picture(user.pk)

    user.refresh_from_db()
    assert user.profile_picture.name == newer_name
    assert not user.profile_picture_thumbnail
    assert not user.profile_picture_thumbnail_tiny
    assert default_storage.exists(newer_name)
    assert default_storage.exists(stale_name)


@pytest.mark.django_db
def test_picture_processing_preserves_a_concurrently_generated_thumbnail(user, monkeypatch):
    user.profile_picture.save('account.png', ContentFile(_png_bytes('red')), save=True)
    existing_name = default_storage.save('profile_pictures/concurrent.webp', ContentFile(_png_bytes('blue')))
    generated = []

    def create_with_concurrent_write(image, size, *, save):
        if size == 'default':
            User.objects.filter(pk=user.pk).update(profile_picture_thumbnail=existing_name)
        thumbnail = create_thumbnail(image, size, save=save)
        if size == 'default':
            generated.append(thumbnail.name)
        return thumbnail

    monkeypatch.setattr('eventyay.person.tasks.process_image', lambda **kwargs: True)
    monkeypatch.setattr('eventyay.person.tasks.create_thumbnail', create_with_concurrent_write)
    process_user_profile_picture(user.pk)

    user.refresh_from_db()
    assert user.profile_picture_thumbnail.name == existing_name
    assert default_storage.exists(existing_name)
    assert generated and not default_storage.exists(generated[0])


@pytest.mark.django_db
def test_process_user_profile_picture_clears_stale_thumbnails_for_svg(user):
    set_account_thumbnails(user)
    user.profile_picture.save(
        'vector.svg',
        ContentFile(b'<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"></svg>'),
        save=True,
    )
    process_user_profile_picture(user.pk)

    user.refresh_from_db()
    assert user.profile_picture.name.endswith('.svg')
    assert not user.profile_picture_thumbnail
    assert not user.profile_picture_thumbnail_tiny


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_public_speaker_page_only_lists_released_public_sessions(client, user_with_defaults, event, other_event):
    speaker = user_with_defaults
    url = reverse('presale:speaker.public', kwargs={'code': speaker.code})
    assert client.get(url).status_code == 404
    speaker.public_speaker_page = True
    speaker.save(update_fields=['public_speaker_page'])

    for conference in (event, other_event):
        submission_type = open_cfp(conference)
        with scope(event=conference):
            SpeakerProfile.objects.create(event=conference, user=speaker, biography='Event-only biography')
            schedule = Schedule.objects.create(event=conference, version='v1', published=timezone.now())
            room = Room.objects.create(event=conference, name='Main')
            for visible in (True, False):
                talk = Submission.objects.create(
                    event=conference,
                    title=f'{"Keynote" if visible else "Hidden"} at {conference.slug}',
                    submission_type=submission_type,
                    state=SubmissionStates.CONFIRMED,
                    content_locale='en',
                )
                talk.speakers.add(speaker)
                TalkSlot.objects.create(
                    schedule=schedule,
                    submission=talk,
                    room=room,
                    start=conference.date_from,
                    end=conference.date_from + timedelta(hours=1),
                    is_visible=visible,
                )

    response = client.get(url)
    assert response.status_code == 200
    page = BeautifulSoup(response.content, 'lxml')
    for text in ('Ana Speaker', 'Default speaker biography', 'Staff Engineer', 'Open Org'):
        assert text in page.get_text()
    assert page.find('img', src=speaker.default_speaker_photo_url)
    for conference in (event, other_event):
        assert f'Keynote at {conference.slug}' in page.get_text()
        assert page.find('a', href=lambda href: href and href.endswith(str(conference.urls.base)))
    for private in ('Hidden at', 'Event-only biography', speaker.email):
        assert private not in response.content.decode()

    other_event.is_public = False
    other_event.save(update_fields=['is_public'])
    response = client.get(url)
    assert b'Keynote at testevent' in response.content
    assert b'Keynote at otherevent' not in response.content
    other_event.is_public = True
    other_event.save(update_fields=['is_public'])

    with scope(event=event):
        SpeakerProfile.objects.filter(user=speaker).update(removed_at=timezone.now())
    with scope(event=other_event):
        Schedule.objects.filter(version='v1').update(published=None)
    response = client.get(url)
    assert response.status_code == 200
    for conference in (event, other_event):
        assert str(conference.name) not in response.content.decode()
        assert f'Keynote at {conference.slug}' not in response.content.decode()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_soft_deleted_speaker_page_returns_404(client, user_with_defaults):
    speaker = user_with_defaults
    speaker.public_speaker_page = True
    speaker.save(update_fields=['public_speaker_page'])
    url = reverse('presale:speaker.public', kwargs={'code': speaker.code})
    assert client.get(url).status_code == 200

    speaker.soft_delete()
    assert client.get(url).status_code == 404
