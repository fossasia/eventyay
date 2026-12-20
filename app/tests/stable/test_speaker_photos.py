import json
from datetime import timedelta
from io import BytesIO
from unittest.mock import Mock, patch

import pytest
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.utils import timezone
from django_scopes import scope
from PIL import Image
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from eventyay.api.serializers.speaker import SpeakerUpdateSerializer
from eventyay.base.models import CachedFile, SpeakerProfile
from eventyay.cfp.flow import ProfileStep
from eventyay.person.forms.profile import SpeakerProfileForm
from eventyay.person.photos import MAX_BYTES, PROCESSED_PHOTO_HEADER, SPEAKER_PHOTO_VERSION, prepare_speaker_photo
from eventyay.person.tasks import process_user_profile_picture


def upload(size=(600, 600), fmt='PNG', **kwargs):
    image = Image.new('RGB', size, 'red')
    image.paste('blue', (0, 0, image.width // 3, image.height))
    buffer = BytesIO()
    image.save(buffer, fmt, **kwargs)
    # A misleading filename and type should never determine the decoder.
    return SimpleUploadedFile('photo.jpg', buffer.getvalue(), 'image/jpeg')


def box(side, x=0, y=0):
    return {'x': x, 'y': y, 'width': side, 'height': side}


@pytest.mark.parametrize(('size', 'crop', 'expected'), [
    ((600, 600), None, 600),
    ((900, 1600), box(740, 80, 120), 740),
    ((2000, 700), box(650, 1350, 50), 650),
    ((900, 1600), None, 900),
    ((1200, 1200), None, 1200),
    ((3000, 4000), box(2400), 1200),
])
def test_native_square_size(size, crop, expected):
    with Image.open(prepare_speaker_photo(upload(size), crop)) as photo:
        assert photo.format == 'WEBP'
        assert photo.size == (expected, expected)


@pytest.mark.parametrize('size', [(599, 1200), (2000, 599), (400, 400)])
def test_short_edge(size):
    with pytest.raises(ValidationError, match=f'{size[0]} × {size[1]}'):
        prepare_speaker_photo(upload(size))


@pytest.mark.parametrize('crop', [
    box(599), box(600, -1), box(600, y=301), box(600, 1), box(600, 0.5), box(600, True),
    dict(box(600), height=601), {'width': 600}, [], '600',
])
def test_reject_invalid_crop(crop):
    with pytest.raises(ValidationError, match='area'):
        prepare_speaker_photo(upload((600, 900)), crop)


def test_exif_orientation_and_removal():
    exif = Image.Exif()
    exif[274] = 6  # Rotate 90 degrees clockwise.
    exif[315] = 'Photographer'
    with Image.open(prepare_speaker_photo(upload((600, 900), 'JPEG', exif=exif), box(600, 300))) as photo:
        assert photo.size == (600, 600)
        assert not photo.getexif()
        assert photo.getpixel((500, 10))[2] > 240
        assert photo.getpixel((500, 500))[0] > 240
    with pytest.raises(ValidationError, match='900 × 599'):
        prepare_speaker_photo(upload((599, 900), 'JPEG', exif=exif))


@pytest.mark.parametrize('fmt', ['WEBP', 'PNG'])
def test_reject_animations(fmt):
    animated = upload(fmt=fmt, save_all=True, append_images=[Image.new('RGB', (600, 600), 'yellow')], duration=100)
    with pytest.raises(ValidationError, match='Animated'):
        prepare_speaker_photo(animated)


def test_upload_limits(monkeypatch):
    with pytest.raises(ValidationError, match='10 MB'):
        prepare_speaker_photo(ContentFile(b'x' * (MAX_BYTES + 1)))
    # Check the header limit before decoding any of the oversized raster.
    image = Image.new('1', (8000, 5001))
    buffer = BytesIO()
    image.save(buffer, 'PNG')
    monkeypatch.setattr(Image.Image, 'load', lambda self: pytest.fail('Decoded oversized image'))
    with pytest.raises(ValidationError, match='40 megapixels'):
        prepare_speaker_photo(ContentFile(buffer.getvalue()))


def test_reject_unsupported_or_corrupt_content():
    for data in (upload(fmt='GIF').read(), b'<svg/>', b'not an image', upload().read()[:-40]):
        with pytest.raises(ValidationError):
            prepare_speaker_photo(SimpleUploadedFile('photo.png', data, 'image/png'))


@pytest.mark.django_db
def test_speaker_photo_help_preserves_configured_markdown(event, user):
    with scope(event=event):
        form = SpeakerProfileForm(
            event=event, user=user,
            field_configuration=[{'key': 'avatar', 'help_text': {'en': 'Use a **headshot**.'}}],
        )
        html = render_to_string('common/avatar.html', {'form': form})
    assert '<strong>headshot</strong>' in html
    assert html.count('Upload a photo of at least') == 1


@pytest.mark.django_db
def test_prefixed_speaker_upload_and_invalid_crop(user, event):
    with scope(event=event):
        form = SpeakerProfileForm(
            event=event, user=user, prefix='speaker',
            files={'speaker-avatar': upload((1800, 700), 'WEBP')},
            data={'speaker-avatar_crop': json.dumps(box(600))},
        )
        form.is_valid()
        with Image.open(form.cleaned_data['avatar']) as photo:
            assert photo.size == (600, 600)
            assert photo.getpixel((300, 300))[2] > 240
        for crop in ('bad', 'null', json.dumps(box(599))):
            form = SpeakerProfileForm(
                event=event, user=user, files={'avatar': upload()}, data={'avatar_crop': crop},
            )
            assert 'avatar' in form.errors


@pytest.mark.django_db
@pytest.mark.parametrize(('size', 'crop', 'valid'), [
    ((1800, 600), None, True),
    ((1800, 600), box(600), True),
    ((600, 600), None, True),
    ((2000, 599), None, False),
    ((900, 900), box(599), False),
    ((900, 900), box(600, x=301), False),
])
def test_api_upload(event, user, settings, tmp_path, size, crop, valid):
    settings.MEDIA_ROOT = str(tmp_path)
    request = Request(APIRequestFactory().patch('/'))
    request.user = user
    with scope(event=event):
        profile, _ = SpeakerProfile.objects.get_or_create(event=event, user=user)
        cached = CachedFile.objects.create(
            filename='photo.jpg', type='image/jpeg', expires=timezone.now() + timedelta(days=1),
            session_key=f'api-upload-{type(user)}-{user.pk}',
        )
        cached.file.save('photo.jpg', upload(size))
        data = {'avatar': f'file:{cached.pk}'}
        if crop is not None:
            data['avatar_crop'] = crop
        serializer = SpeakerUpdateSerializer(
            profile, data=data, partial=True, context={'event': event, 'request': request}
        )
        if not valid:
            assert not serializer.is_valid()
            assert 'avatar' in serializer.errors
            return
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        profile.refresh_from_db()
        with Image.open(profile.photo) as photo:
            assert photo.size == (600, 600)
            # Left-aligned selections are blue. A centered crop is red.
            assert photo.getpixel((300, 300))[2 if crop else 0] > 240


@pytest.mark.django_db
def test_thumbnails_keep_crop_and_original(event, user, settings, tmp_path, django_capture_on_commit_callbacks):
    settings.MEDIA_ROOT = str(tmp_path)
    photo = prepare_speaker_photo(upload((1800, 900)), box(600))
    original = photo.read()
    with scope(event=event):
        profile, _ = SpeakerProfile.objects.get_or_create(event=event, user=user)
        profile.photo.save(photo.name, photo)
        with django_capture_on_commit_callbacks(execute=True):
            profile.queue_photo_processing(processed=True)
        profile.refresh_from_db()
        assert profile.photo.read() == original
        for thumbnail, side in ((profile.photo_thumbnail, 460), (profile.photo_thumbnail_tiny, 64)):
            with Image.open(thumbnail) as image:
                assert image.size == (side, side)
                assert image.getpixel((side - 1, side - 1))[2] > 240


@pytest.mark.django_db
@pytest.mark.parametrize('source', ['legacy', 'external', 'missing', 'deleted', 'unavailable'])
def test_edit_profile_with_required_photo(event, user, source, settings, tmp_path, monkeypatch):
    settings.MEDIA_ROOT = str(tmp_path)
    with scope(event=event):
        event.cfp.fields['avatar']['visibility'] = 'required'
        if source == 'external':
            user.profile = {'avatar': {'url': 'https://example.org/photo.jpg'}}
            user.save(update_fields=['profile'])
        profile = user.event_profile(event)
        if source == 'legacy':
            profile.photo.save('legacy.gif', upload((200, 300), 'GIF'))
        elif source in ('deleted', 'unavailable'):
            profile.photo = 'speaker_photos/missing.gif'
            profile.save(update_fields=['photo'])
            if source == 'unavailable':
                monkeypatch.setattr(profile.photo.storage, 'exists', Mock(side_effect=OSError('Storage unavailable')))
        original_url = profile.get_photo_url()
        form = SpeakerProfileForm(
            event=event, user=user, with_email=False,
            data={'fullname': 'Edited Name', 'biography': 'Updated biography'},
        )
        if source in ('missing', 'deleted', 'unavailable'):
            assert 'avatar' in form.errors
            return
        assert form.is_valid(), form.errors
        form.save()
        profile.refresh_from_db()
        assert profile.display_name == 'Edited Name'
        assert profile.get_photo_url() == original_url
        assert profile.has_photo


@pytest.mark.django_db
def test_api_keeps_required_legacy_photo(event, user):
    with scope(event=event):
        profile, _ = SpeakerProfile.objects.get_or_create(event=event, user=user)
        profile.photo = 'speaker_photos/legacy.gif'
        profile.save(update_fields=['photo'])
        event.cfp.fields['avatar']['visibility'] = 'required'
        serializer = SpeakerUpdateSerializer(
            profile, data={'fullname': 'Edited Name', 'email': 'edited@example.org', 'biography': 'Bio'},
            context={'event': event},
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        profile.refresh_from_db()
        assert profile.photo.name == 'speaker_photos/legacy.gif'


@pytest.mark.django_db
def test_prefixed_wizard_keeps_last_valid_crop_on_back(event, user, monkeypatch):
    step = ProfileStep(event)
    step.file_storage = InMemoryStorage()
    step.cfp_session = {'data': {}, 'files': {}}
    monkeypatch.setattr(step, 'get_form_kwargs', lambda: {'event': event, 'user': user, 'prefix': 'speaker'})
    monkeypatch.setattr(step, 'get_social_media_formset', lambda data: None)
    factory = RequestFactory()
    with scope(event=event):
        step.post(factory.post('/profile/', {
            'action': 'back',
            'speaker-avatar': upload((1800, 700)),
            'speaker-avatar_crop': json.dumps(box(600)),
        }))
        staged = step.get_files()['speaker-avatar']
        with Image.open(staged) as photo:
            assert photo.size == (600, 600)
            assert photo.getpixel((300, 300)) == (0, 0, 255)

        step.post(factory.post('/profile/', {
            'action': 'back',
            'speaker-avatar': upload((599, 900)),
            'other': SimpleUploadedFile('other.txt', b'other'),
        }))
        assert step.get_files()['other'].read() == b'other'
        with patch('eventyay.person.photos.prepare_speaker_photo') as prepare:
            form = step.get_form(from_storage=True)
            form.is_valid()
            assert form.cleaned_data['avatar'].read() == step.get_files()['speaker-avatar'].read()
            prepare.assert_not_called()


@pytest.mark.django_db
def test_old_session_uploads_are_revalidated(event, user):
    step = ProfileStep(event)
    step.file_storage = InMemoryStorage()
    step.cfp_session = {'files': {'profile': {}}}
    with scope(event=event):
        for width in (599, 900):
            original = upload((width, 1200), 'WEBP')
            original.name = 'speaker.webp'
            # Client-supplied metadata must not become a trusted session marker.
            original.content_type_extra = {'speaker_photo_version': SPEAKER_PHOTO_VERSION}
            step.cfp_session['files']['profile']['avatar'] = step.store_upload(original)
            form = SpeakerProfileForm(event=event, user=user, files=step.get_files(), data={})
            form.is_valid()
            if width == 599:
                assert 'avatar' in form.errors
            else:
                with Image.open(form.cleaned_data['avatar']) as square:
                    assert square.size == (900, 900)


@pytest.mark.django_db
def test_copied_photo_task_preserves_single_argument(user, django_capture_on_commit_callbacks):
    with patch.object(process_user_profile_picture, 'apply_async') as enqueue:
        with django_capture_on_commit_callbacks(execute=True):
            user.queue_profile_picture_processing(processed_name='profile_pictures/copy.webp')
        enqueue.assert_called_once_with(
            args=[user.pk], headers={PROCESSED_PHOTO_HEADER: 'profile_pictures/copy.webp'}
        )


@pytest.mark.django_db
def test_copied_legacy_webp_still_gets_processed(
    event, user, settings, tmp_path, django_capture_on_commit_callbacks
):
    settings.MEDIA_ROOT = str(tmp_path)
    with scope(event=event):
        profile, _ = SpeakerProfile.objects.get_or_create(event=event, user=user)
        profile.photo.save('legacy.webp', upload(fmt='WEBP'))
        with patch('eventyay.person.tasks.process_image', return_value=True) as process:
            with django_capture_on_commit_callbacks(execute=True):
                profile.queue_photo_processing()
        process.assert_called_once()
        assert process.call_args.kwargs['image'].name == profile.photo.name
