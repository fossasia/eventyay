from io import BytesIO

import pytest
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django_scopes import scopes_disabled
from PIL import Image

from eventyay.base.models import User
from eventyay.consts import SizeKey
from eventyay.eventyay_common.utils import encode_email


def _png(name='photo.png', size=(64, 64)):
    buffer = BytesIO()
    Image.new('RGB', size, (200, 30, 30)).save(buffer, format='PNG')
    return SimpleUploadedFile(name, buffer.getvalue(), content_type='image/png')


def _persona(event, account, name, avatar=None):
    profile = {'display_name': name, 'contact_email': account.email}
    if avatar is not None:
        profile['avatar'] = avatar
    return User.objects.create(
        event=event,
        token_id=encode_email(account.email),
        profile=profile,
        show_publicly=True,
    )


def _run_avatar_cleanup(callbacks):
    for callback in callbacks:
        code = getattr(callback, '__code__', None)
        if code is not None and 'delete_public_avatars' in code.co_names:
            callback()


@pytest.fixture
def media_root(tmp_path):
    with override_settings(MEDIA_ROOT=str(tmp_path), MEDIA_URL='/media/'):
        yield tmp_path


@pytest.mark.django_db
def test_upload_stores_public_photo_and_replaces_persona_avatars(authenticated_client, user, event, media_root):
    with scopes_disabled():
        persona = _persona(event, user, 'Stage', avatar={'url': 'https://example.com/old.png'})
    url = reverse('eventyay_common:account.public-profile')

    response = authenticated_client.post(
        url, {'display_name': 'Stage', 'visibility': 'public', 'avatar': _png()}
    )

    assert response.status_code == 302
    user.refresh_from_db()
    persona.refresh_from_db()
    stored_url = user.profile['avatar']['url']
    assert f'public_profiles/{user.code or f"u{user.pk}"}/' in stored_url
    assert persona.profile['avatar'] == {'url': stored_url}
    assert not user.profile_picture
    _, files = default_storage.listdir(f'public_profiles/{user.code or f"u{user.pk}"}')
    assert len(files) == 1


@pytest.mark.django_db
def test_new_upload_deletes_previous_public_photo(
    authenticated_client, user, media_root, django_capture_on_commit_callbacks
):
    url = reverse('eventyay_common:account.public-profile')
    stored_urls = []
    for name in ('a.png', 'b.png'):
        with django_capture_on_commit_callbacks() as callbacks:
            response = authenticated_client.post(
                url, {'display_name': 'Stage', 'visibility': 'public', 'avatar': _png(name)}
            )
        assert response.status_code == 302
        user.refresh_from_db()
        stored_urls.append(user.profile['avatar']['url'])
        _run_avatar_cleanup(callbacks)

    assert stored_urls[1] != stored_urls[0]
    directory = f'public_profiles/{user.code or f"u{user.pk}"}'
    _, files = default_storage.listdir(directory)
    assert len(files) == 1
    assert stored_urls[1].endswith(files[0])


@pytest.mark.django_db
def test_concurrent_staged_upload_is_not_deleted_by_earlier_save(
    authenticated_client, user, media_root, django_capture_on_commit_callbacks
):
    from eventyay.base.public_profile import store_public_avatar

    url = reverse('eventyay_common:account.public-profile')
    first = authenticated_client.post(url, {'display_name': 'Stage', 'visibility': 'public', 'avatar': _png('a.png')})
    assert first.status_code == 302
    user.refresh_from_db()
    first_url = user.profile['avatar']['url']

    # Simulate another request that already staged its upload before acquiring the lock.
    staged = store_public_avatar(user, _png('b.png').read(), 'png')
    staged_filename = staged['url'].rsplit('/', 1)[1]

    with django_capture_on_commit_callbacks() as callbacks:
        second = authenticated_client.post(
            url, {'display_name': 'Stage', 'visibility': 'public', 'avatar': _png('c.png')}
        )
    assert second.status_code == 302
    _run_avatar_cleanup(callbacks)

    directory = f'public_profiles/{user.code or f"u{user.pk}"}'
    _, files = default_storage.listdir(directory)
    user.refresh_from_db()
    assert staged_filename in files
    assert user.profile['avatar']['url'].rsplit('/', 1)[1] in files
    assert first_url.rsplit('/', 1)[1] not in files


@pytest.mark.django_db
def test_default_avatar_sets_marker_and_removes_uploads(
    authenticated_client, user, event, media_root, django_capture_on_commit_callbacks
):
    url = reverse('eventyay_common:account.public-profile')
    authenticated_client.post(url, {'display_name': 'Stage', 'visibility': 'public', 'avatar': _png()})
    with scopes_disabled():
        persona = _persona(event, user, 'Stage', avatar={'url': 'https://example.com/old.png'})

    with django_capture_on_commit_callbacks() as callbacks:
        response = authenticated_client.post(
            url, {'display_name': 'Stage', 'visibility': 'public', 'use_default_avatar': 'on'}
        )
    _run_avatar_cleanup(callbacks)

    assert response.status_code == 302
    user.refresh_from_db()
    persona.refresh_from_db()
    assert user.profile['avatar'] == {'default': True}
    assert persona.profile['avatar'] == user.profile['avatar']
    _, files = default_storage.listdir(f'public_profiles/{user.code or f"u{user.pk}"}')
    assert files == []


@pytest.mark.django_db
def test_name_only_save_keeps_existing_persona_avatars(authenticated_client, user, event, media_root):
    with scopes_disabled():
        first = _persona(event, user, 'Stage', avatar={'url': 'https://example.com/first.png'})
    url = reverse('eventyay_common:account.public-profile')

    authenticated_client.post(url, {'display_name': 'Renamed', 'visibility': 'public'})

    first.refresh_from_db()
    assert first.profile['display_name'] == 'Renamed'
    assert first.profile['avatar'] == {'url': 'https://example.com/first.png'}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('filename', 'content'),
    [
        ('evil.svg', b'<svg xmlns="http://www.w3.org/2000/svg"></svg>'),
        ('notes.txt', b'hello'),
        ('fake.png', b'not an image'),
    ],
)
def test_rejects_non_raster_uploads(authenticated_client, user, media_root, filename, content):
    url = reverse('eventyay_common:account.public-profile')
    upload = SimpleUploadedFile(filename, content)

    response = authenticated_client.post(url, {'display_name': 'Stage', 'visibility': 'public', 'avatar': upload})

    assert response.status_code == 200
    user.refresh_from_db()
    assert 'avatar' not in (user.profile or {})


@pytest.mark.django_db
def test_rejects_oversized_upload(authenticated_client, user, media_root, settings):
    settings.MAX_SIZE_CONFIG = {**settings.MAX_SIZE_CONFIG, SizeKey.UPLOAD_SIZE_IMAGE: 10}
    url = reverse('eventyay_common:account.public-profile')

    response = authenticated_client.post(url, {'display_name': 'Stage', 'visibility': 'public', 'avatar': _png()})

    assert response.status_code == 200
    assert 'too large' in response.content.decode()


@pytest.mark.django_db
def test_upload_and_default_avatar_together_is_rejected(authenticated_client, user, media_root):
    url = reverse('eventyay_common:account.public-profile')

    response = authenticated_client.post(
        url,
        {'display_name': 'Stage', 'visibility': 'public', 'avatar': _png(), 'use_default_avatar': 'on'},
    )

    assert response.status_code == 200
    user.refresh_from_db()
    assert 'avatar' not in (user.profile or {})


@pytest.mark.django_db
def test_page_shows_visibility_help_texts_and_preview_module(authenticated_client):
    response = authenticated_client.get(reverse('eventyay_common:account.public-profile'))

    html = response.content.decode()
    assert 'Display your public profile information to other participants.' in html
    assert 'Participate without displaying your name, photo or other identifying profile information' in html
    assert 'Event organizers can still identify your account' in html
    assert 'eventyay-common/js/public-profile-preview.js' in html
    assert 'data-public-profile-preview' in html


@pytest.mark.django_db
def test_account_navigation_order_and_general_settings_link(authenticated_client):
    response = authenticated_client.get(reverse('eventyay_common:account.general'))

    labels = [str(item['label']) for item in response.context['nav_items']]
    assert labels == [
        'General',
        'Public profile',
        'Notifications',
        'Two-factor authentication',
        'OAuth applications',
        'History',
    ]
    assert reverse('eventyay_common:account.public-profile') in response.content.decode()


@pytest.mark.django_db
def test_preview_hides_avatar_on_validation_error_when_use_default_checked(
    authenticated_client, user, media_root
):
    with scopes_disabled():
        user.profile = {
            'display_name': 'Stage',
            'video_public_visibility': 'public',
            'avatar': {'url': '/media/public_profiles/existing.png'},
        }
        user.save(update_fields=['profile'])
    url = reverse('eventyay_common:account.public-profile')

    response = authenticated_client.post(
        url,
        {
            'display_name': 'Stage',
            'visibility': 'invalid',
            'use_default_avatar': 'on',
        },
    )

    assert response.status_code == 200
    assert response.context['preview']['show_avatar'] is False
