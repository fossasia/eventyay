import random
import pytest
from io import BytesIO
from PIL import Image
from django.core.exceptions import FieldDoesNotExist
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils.datastructures import MultiValueDict
from django_scopes import scope
from eventyay.base.forms.user import UserSettingsForm
from eventyay.submission.forms.submission import InfoForm
from eventyay.person.forms.profile import SpeakerProfileForm
from eventyay.base.models import Submission, User, SpeakerProfile, SubmissionType

def _create_test_image(color="red", format="PNG", width=100, height=100):
    img = Image.new("RGB", (width, height), color)
    buf = BytesIO()
    img.save(buf, format=format)
    buf.seek(0)
    return SimpleUploadedFile(f"test.{format.lower()}", buf.read(), content_type=f"image/{format.lower()}")


def _create_test_svg():
    return SimpleUploadedFile(
        'test.svg',
        b'<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>',
        content_type='image/svg+xml',
    )

@pytest.mark.django_db
def test_info_form_clean_image_with_new_upload(event, settings):
    settings.IMAGE_DEFAULT_MAX_WIDTH = 1000
    settings.IMAGE_DEFAULT_MAX_HEIGHT = 1000
    
    upload = _create_test_image()
    with scope(event=event):
        form = InfoForm(
            event=event,
            data={'title': 'Test submission', 'abstract': 'Test abstract', 'content_locale': 'en'},
            files=MultiValueDict({'image': [upload]})
        )
        
        # We only care about the clean_image part. Even if the form is invalid for other reasons,
        # clean_image runs if the field itself is valid so far. We can just call is_valid()
        form.is_valid()
        
        # Check if 'image' is in cleaned_data and it got optimized
        cleaned_image = form.cleaned_data.get('image')
        assert cleaned_image is not None
        assert cleaned_image.name.endswith('.webp')
        assert cleaned_image.content_type == 'image/webp'


@pytest.mark.django_db
def test_info_form_clean_image_with_svg_upload(event):
    with scope(event=event):
        form = InfoForm(
            event=event,
            data={'title': 'Test submission', 'abstract': 'Test abstract', 'content_locale': 'en'},
            files=MultiValueDict({'image': [_create_test_svg()]}),
        )

        form.is_valid()

        assert form.cleaned_data['image'].content_type == 'image/svg+xml'

@pytest.mark.django_db
def test_info_form_clean_image_without_new_upload(event):
    # Setup submission with an existing image
    with scope(event=event):
        sub_type = SubmissionType(event=event, name="Test Type")
        submission = Submission(event=event, title="Existing", submission_type=sub_type, pk=1)
        existing_image = _create_test_image()
        submission.image.save('test.png', existing_image, save=False)
        
        # Form submitted without 'image' in files
        form = InfoForm(
            event=event,
            instance=submission,
            data={'title': 'Test submission', 'abstract': 'Test abstract', 'content_locale': 'en'},
            files=MultiValueDict({})
        )
        
        form.is_valid()
        cleaned_image = form.cleaned_data.get('image')
        
        # It should return the original image untouched
        assert cleaned_image == submission.image

@pytest.mark.django_db
def test_speaker_profile_form_saves_optimized_avatar_upload(user, event, settings):
    settings.IMAGE_DEFAULT_MAX_WIDTH = 1000
    settings.IMAGE_DEFAULT_MAX_HEIGHT = 1000
    
    with scope(event=event):
        profile, _ = SpeakerProfile.objects.get_or_create(user=user, event=event)
        
        upload = _create_test_image()
        form = SpeakerProfileForm(
            user=user,
            event=event,
            instance=profile,
            data={
                'fullname': user.fullname,
                'email': user.email,
                'biography': 'Test biography',
            },
            files=MultiValueDict({'avatar': [upload]})
        )
        
        assert form.is_valid(), form.errors
        assert 'get_gravatar' not in form.fields
        
        cleaned_avatar = form.cleaned_data.get('avatar')
        assert cleaned_avatar is not None
        assert cleaned_avatar.name.endswith('.webp')
        assert cleaned_avatar.content_type == 'image/webp'

        form.save()
        user.refresh_from_db()

        assert user.avatar
        assert user.avatar.storage.exists(user.avatar.name)
        assert user.avatar.name.endswith('.webp')


@pytest.mark.django_db
def test_speaker_profile_form_clean_avatar_with_svg_upload(user, event):
    with scope(event=event):
        profile, _ = SpeakerProfile.objects.get_or_create(user=user, event=event)
        form = SpeakerProfileForm(
            user=user,
            event=event,
            instance=profile,
            data={'name': 'Test User', 'email': user.email},
            files=MultiValueDict({'avatar': [_create_test_svg()]}),
        )

        form.is_valid()

        assert form.cleaned_data['avatar'].content_type == 'image/svg+xml'

@pytest.mark.django_db
def test_speaker_profile_form_clean_avatar_without_new_upload(user, event):
    with scope(event=event):
        profile, _ = SpeakerProfile.objects.get_or_create(user=user, event=event)
        existing_avatar = _create_test_image()
        profile.avatar.save('avatar.png', existing_avatar)
        
        form = SpeakerProfileForm(
            user=user,
            event=event,
            instance=profile,
            data={'name': 'Test User', 'email': user.email},
            files=MultiValueDict({})
        )
        
        form.is_valid()
        cleaned_avatar = form.cleaned_data.get('avatar')

        assert cleaned_avatar == profile.avatar


@pytest.mark.django_db
def test_speaker_profile_form_save_preserves_existing_avatar(user, event):
    with scope(event=event):
        profile, _ = SpeakerProfile.objects.get_or_create(user=user, event=event)
        user.avatar.save('existing-speaker-photo.png', _create_test_image(), save=True)
        original_avatar_name = user.avatar.name
        with user.avatar.storage.open(original_avatar_name, 'rb') as stored_avatar:
            original_avatar_contents = stored_avatar.read()

        form = SpeakerProfileForm(
            user=user,
            event=event,
            instance=profile,
            data={
                'fullname': user.fullname,
                'email': user.email,
                'biography': 'Test biography',
            },
            files=MultiValueDict({}),
        )

        assert form.is_valid(), form.errors
        form.save()
        user.refresh_from_db()

        assert user.avatar.name == original_avatar_name
        assert user.avatar.storage.exists(user.avatar.name)
        with user.avatar.storage.open(user.avatar.name, 'rb') as stored_avatar:
            assert stored_avatar.read() == original_avatar_contents


@pytest.mark.django_db
def test_existing_local_speaker_avatar_is_preserved_by_unrelated_user_save(user):
    user.avatar.save('previously-fetched.png', _create_test_image(), save=True)
    user.profile_picture.save('account-photo.png', _create_test_image(color='blue'), save=True)
    avatar_name = user.avatar.name
    profile_picture_name = user.profile_picture.name
    assert user.avatar.storage.exists(avatar_name)
    assert user.profile_picture.storage.exists(profile_picture_name)
    user.fullname = 'Updated Name'
    user.save(update_fields=['fullname'])
    user.refresh_from_db()

    assert user.avatar.name == avatar_name
    assert user.avatar.storage.exists(avatar_name)
    assert user.profile_picture.name == profile_picture_name
    assert user.profile_picture.storage.exists(profile_picture_name)


@pytest.mark.django_db
def test_user_image_fields_remain_and_gravatar_preference_field_is_removed():
    assert User._meta.get_field('avatar').upload_to
    assert User._meta.get_field('profile_picture').upload_to
    with pytest.raises(FieldDoesNotExist):
        User._meta.get_field('get_gravatar')


@pytest.mark.django_db
def test_required_speaker_photo_still_requires_direct_upload(user, event):
    with scope(event=event):
        profile, _ = SpeakerProfile.objects.get_or_create(user=user, event=event)
        event.cfp.fields['avatar']['visibility'] = 'required'
        event.cfp.save(update_fields=['fields'])

        form = SpeakerProfileForm(
            data={'fullname': user.fullname, 'email': user.email},
            event=event,
            user=user,
            instance=profile,
        )

        assert not form.is_valid()
        assert 'avatar' in form.errors
        assert 'Please provide a speaker photo!' in str(form.errors['avatar'])


def _create_truncated_jpeg():
    # Random noise keeps the encoded file large, so cutting it in half really truncates it.
    # Django's ImageField only calls verify(), which accepts this file; decoding it fails later.
    random.seed(1)
    img = Image.new('RGB', (300, 300))
    img.putdata([tuple(random.randint(0, 255) for _ in range(3)) for _ in range(300 * 300)])
    buf = BytesIO()
    img.save(buf, format='JPEG')
    data = buf.getvalue()
    return SimpleUploadedFile('broken.jpg', data[: len(data) // 2], content_type='image/jpeg')


@pytest.mark.django_db
def test_info_form_clean_image_with_truncated_jpeg(event):
    with scope(event=event):
        form = InfoForm(
            event=event,
            data={'title': 'Test submission', 'abstract': 'Test abstract', 'content_locale': 'en'},
            files=MultiValueDict({'image': [_create_truncated_jpeg()]}),
        )

        assert form.is_valid() is False
        assert 'image' in form.errors
        assert 'Failed to process image' in str(form.errors['image'])


@pytest.mark.django_db
def test_speaker_profile_form_clean_avatar_with_truncated_jpeg(user, event):
    with scope(event=event):
        profile, _ = SpeakerProfile.objects.get_or_create(user=user, event=event)
        form = SpeakerProfileForm(
            user=user,
            event=event,
            instance=profile,
            data={'name': 'Test User', 'email': user.email},
            files=MultiValueDict({'avatar': [_create_truncated_jpeg()]}),
        )

        assert form.is_valid() is False
        assert 'avatar' in form.errors
        assert 'Failed to process image' in str(form.errors['avatar'])


@pytest.mark.django_db
def test_user_settings_form_clean_profile_picture_with_truncated_jpeg(user):
    form = UserSettingsForm(
        instance=user,
        user=user,
        data={'fullname': 'Test User', 'locale': 'en', 'timezone': 'UTC'},
        files=MultiValueDict({'profile_picture': [_create_truncated_jpeg()]}),
    )

    assert form.is_valid() is False
    assert 'profile_picture' in form.errors
    assert 'Failed to process image' in str(form.errors['profile_picture'])
