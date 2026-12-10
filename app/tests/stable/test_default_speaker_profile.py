"""Default speaker profile in account settings and per-event prefill (#7991)."""

import io
from datetime import timedelta

import pytest
from bs4 import BeautifulSoup
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django_scopes import scope, scopes_disabled
from PIL import Image

from eventyay.base.models import Event, SpeakerProfile, SubmissionType
from eventyay.cfp.flow import CfPFlow
from eventyay.person.forms.profile import SpeakerProfileForm


def _png_bytes(color='red'):
    buffer = io.BytesIO()
    Image.new('RGB', (16, 16), color=color).save(buffer, format='PNG')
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
    user.profile_picture.save('default_pic.png', ContentFile(_png_bytes('green')), save=True)
    return user


@pytest.fixture
def profile_for(django_capture_on_commit_callbacks):
    def _get(user, event):
        with scopes_disabled(), django_capture_on_commit_callbacks(execute=True):
            profile = user.event_profile(event)
        profile.refresh_from_db()
        return profile

    return _get


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_account_settings_saves_and_clears_default_speaker_profile(authenticated_client, user):
    url = reverse('eventyay_common:account.general')
    get_response = authenticated_client.get(url)
    assert get_response.status_code == 200
    doc = BeautifulSoup(get_response.content, 'lxml')
    for field_name in ('profile_picture', 'default_job_title', 'default_organization', 'default_biography'):
        assert doc.find(attrs={'name': field_name}) is not None

    save_response = authenticated_client.post(
        url,
        {
            'fullname': 'Ana Speaker',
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
    assert user.default_job_title == 'Principal Engineer'
    assert user.default_organization == 'FOSSASIA'
    assert user.default_biography == '<p>Writes open source tools.</p>'

    clear_response = authenticated_client.post(
        url,
        {
            'fullname': 'Ana Speaker',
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
    with profile.photo.open('rb') as copied, user_with_defaults.profile_picture.open('rb') as original:
        assert copied.read() == original.read()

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
    with profile.photo.open('rb') as fh:
        assert fh.read() == default_bytes


@pytest.mark.django_db
def test_changing_account_defaults_later_does_not_change_existing_event_profile(
    authenticated_client, user_with_defaults, event, profile_for
):
    profile = profile_for(user_with_defaults, event)
    original_photo_name = profile.photo.name
    with profile.photo.open('rb') as fh:
        original_photo_bytes = fh.read()

    response = authenticated_client.post(
        reverse('eventyay_common:account.general'),
        {
            'fullname': 'Renamed Account',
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
            files={'avatar': SimpleUploadedFile('event_a.png', _png_bytes('purple'), content_type='image/png')},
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
    user_with_defaults, event, other_event, third_event, profile_for
):
    first = profile_for(user_with_defaults, event)
    second = profile_for(user_with_defaults, other_event)
    second_photo_name = second.photo.name

    with scope(event=event):
        form = SpeakerProfileForm(
            data={
                'fullname': 'Updated Default Name',
                'biography': '<p>Updated default bio</p>',
                'job_title': 'CTO',
                'organization': 'New Company',
                'save_as_default': 'on',
            },
            files={'avatar': SimpleUploadedFile('new_default.png', _png_bytes('orange'), content_type='image/png')},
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

    assert user_with_defaults.fullname == 'Updated Default Name'
    assert user_with_defaults.default_biography == '<p>Updated default bio</p>'
    assert user_with_defaults.default_job_title == 'CTO'
    assert user_with_defaults.default_organization == 'New Company'
    assert user_with_defaults.profile_picture.name
    assert user_with_defaults.profile_picture.name.startswith('profile_pictures/')
    assert user_with_defaults.profile_picture.name != first.photo.name
    assert default_storage.exists(user_with_defaults.profile_picture.name)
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
    user_with_defaults, event, profile_for
):
    profile = profile_for(user_with_defaults, event)
    assert profile.has_own_photo
    assert user_with_defaults.has_profile_picture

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
        form.save()

    profile.refresh_from_db()
    user_with_defaults.refresh_from_db()
    assert not profile.photo
    assert not user_with_defaults.profile_picture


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
def test_save_as_default_checkbox_not_exposed_on_orga_form_or_cfp_editor(user_with_defaults, event):
    with scope(event=event):
        orga_form = SpeakerProfileForm(event=event, user=user_with_defaults, allow_no_email=True)
        assert 'save_as_default' not in orga_form.fields

        editor_steps = CfPFlow(event).get_editor_config()
    profile_step = next(step for step in editor_steps if step['identifier'] == 'profile')
    editor_field_keys = {field['key'] for field in profile_step['fields']}
    assert 'save_as_default' not in editor_field_keys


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

    url = reverse('cfp:event.user.view', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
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
def test_cfp_submission_wizard_prefills_from_defaults_across_two_events(
    authenticated_client, user_with_defaults, event, other_event
):
    submission_types = {}
    for target_event in (event, other_event):
        with scope(event=target_event):
            target_event.is_public = True
            target_event.talks_published = True
            target_event.feature_flags['use_tracks'] = False
            target_event.save()
            submission_types[target_event.pk], _ = SubmissionType.objects.get_or_create(
                event=target_event,
                defaults={'name': 'Talk'},
            )

    def start_submission(target_event, title):
        start_url = reverse(
            'cfp:event.submit',
            kwargs={'organizer': target_event.organizer.slug, 'event': target_event.slug},
        )
        redirect_resp = authenticated_client.get(start_url)
        assert redirect_resp.status_code == 302
        info_url = redirect_resp['Location']
        post_info = authenticated_client.post(
            info_url,
            {
                'title': title,
                'submission_type': submission_types[target_event.pk].pk,
                'abstract': 'A talk abstract.',
                'content_locale': 'en',
                'action': 'submit',
            },
        )
        assert post_info.status_code == 302
        return post_info['Location']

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
            files={'avatar': SimpleUploadedFile('fail.png', _png_bytes('cyan'), content_type='image/png')},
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

    assert user_with_defaults.profile_picture.name == original_name
    pic_files = list((media_root / 'profile_pictures').rglob('*.*'))
    assert len(pic_files) == 1
    assert pic_files[0].name == original_name.rsplit('/', 1)[-1]
