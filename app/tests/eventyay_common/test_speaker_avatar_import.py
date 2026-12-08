"""Tests for speaker avatar download during CSV import."""
import datetime as dt
from unittest.mock import MagicMock, patch

import pytest
from django_scopes import scopes_disabled

from eventyay.base.models import Event, SpeakerProfile, User
from eventyay.base.services.talkimport import (
    _normalize_avatar_url,
    _set_external_avatar_url,
    import_speaker_records,
)


@pytest.fixture
def _event():
    with scopes_disabled():
        from django.utils.timezone import now

        from eventyay.base.models.organizer import Organizer, Team

        org = Organizer.objects.create(name='Test Org', slug='testorg')
        Team.objects.create(
            name='Organisers',
            organizer=org,
            can_create_events=True,
            can_change_teams=True,
            can_change_organizer_settings=True,
            can_change_event_settings=True,
            can_change_submissions=True,
        )
        today = now()
        event = Event.objects.create(
            name='Avatar Import Test',
            is_public=True,
            slug='avatartest',
            email='test@test.org',
            date_from=today,
            date_to=today + dt.timedelta(days=1),
            organizer=org,
        )
    return event


# --- Unit tests for URL normalisation ---


@pytest.mark.parametrize(
    'input_url,expected',
    [
        ('https://example.com/photo.png', 'https://example.com/photo.png'),
        ('http://example.com/photo.jpg', 'http://example.com/photo.jpg'),
        ('//example.com/photo.png', 'https://example.com/photo.png'),
        ('', ''),
        ('not-a-url', ''),
        ('ftp://example.com/file', ''),
        ('  https://example.com/photo.png  ', 'https://example.com/photo.png'),
    ],
)
def test_normalize_avatar_url(input_url, expected):
    assert _normalize_avatar_url(input_url) == expected


# --- Helpers ---


def _make_mock_response(data: bytes) -> MagicMock:
    """Return a MagicMock that looks like a non-redirect streaming response."""
    resp = MagicMock()
    resp.is_redirect = False
    resp.raise_for_status = MagicMock()
    # iter_content must yield chunks; wrap in a list so it works for any chunk_size
    resp.iter_content.return_value = iter([data])
    return resp


def _new_profile(event, email, fullname):
    with scopes_disabled():
        user = User.objects.create_user(email=email, password='test', fullname=fullname)
        return SpeakerProfile.objects.create(user=user, event=event)


def _imported(event, email):
    with scopes_disabled():
        user = User.objects.get(email=email)
        return user, SpeakerProfile.objects.get(user=user, event=event)


# --- Unit tests for _set_external_avatar_url ---


@pytest.mark.django_db
def test_set_external_avatar_url_downloads_image(_event):
    """When the URL is reachable, the image becomes this event's speaker photo."""
    profile = _new_profile(_event, 'download@test.com', 'Download Test')
    mock_response = _make_mock_response(b'\x89PNG\r\n\x1a\n' + b'\x00' * 100)

    with patch('eventyay.base.services.talkimport.requests.get', return_value=mock_response) as mock_get:
        fields = _set_external_avatar_url(profile, 'https://example.com/avatars/test.png')

    mock_get.assert_called_once_with(
        'https://example.com/avatars/test.png',
        timeout=(5, 10),
        allow_redirects=False,
        stream=True,
    )
    assert fields == ['photo']
    assert profile.photo.name.startswith('speaker_photos/')
    assert profile.photo.name.endswith('.png')
    assert not profile.user.avatar


@pytest.mark.django_db
def test_set_external_avatar_url_fallback_on_download_failure(_event):
    """When download fails, store the external URL in user.profile as fallback."""
    profile = _new_profile(_event, 'fallback@test.com', 'Fallback Test')

    import requests as req

    with patch(
        'eventyay.base.services.talkimport.requests.get',
        side_effect=req.exceptions.ConnectionError('Connection refused'),
    ):
        fields = _set_external_avatar_url(profile, 'https://dead-server.example.com/avatar.jpg')

    assert fields == []
    profile.user.refresh_from_db()
    assert profile.user.external_avatar_url == 'https://dead-server.example.com/avatar.jpg'
    assert not profile.photo


@pytest.mark.django_db
def test_set_external_avatar_url_keeps_existing_event_photo(_event):
    """If this event already has a speaker photo, skip downloading."""
    from django.core.files.base import ContentFile

    profile = _new_profile(_event, 'existing@test.com', 'Existing Photo')
    with scopes_disabled():
        profile.photo.save('existing.png', ContentFile(b'fake image'), save=True)

    with patch('eventyay.base.services.talkimport.requests.get') as mock_get:
        fields = _set_external_avatar_url(profile, 'https://example.com/new-avatar.png')

    mock_get.assert_not_called()
    assert fields == []


@pytest.mark.parametrize('input_url', ['', 'not-a-url', 'ftp://example.com/img.png'])
def test_set_external_avatar_url_invalid_url_returns_empty(input_url):
    """Empty or invalid URLs return [] and never trigger a download."""
    with patch('eventyay.base.services.talkimport.requests.get') as mock_get:
        fields = _set_external_avatar_url(object(), input_url)
    assert fields == []
    mock_get.assert_not_called()


@pytest.mark.django_db
def test_set_external_avatar_url_handles_unknown_extension(_event):
    """URLs without a recognisable image extension default to .jpg."""
    profile = _new_profile(_event, 'noext@test.com', 'No Extension')
    mock_response = _make_mock_response(b'\xff\xd8\xff' + b'\x00' * 100)

    with patch('eventyay.base.services.talkimport.requests.get', return_value=mock_response):
        fields = _set_external_avatar_url(profile, 'https://example.com/api/avatar?id=123')

    assert fields == ['photo']
    assert profile.photo.name.endswith('.jpg')


# --- Integration tests for import_speaker_records with avatar ---


@pytest.mark.django_db
def test_import_speaker_records_downloads_avatar(_event):
    """Full integration: import_speaker_records downloads avatar when avatar_url is provided."""
    fake_png = b'\x89PNG\r\n\x1a\n' + b'\x00' * 100
    mock_response = _make_mock_response(fake_png)

    with scopes_disabled():
        acting_user = User.objects.create_user(
            email='orga@example.com', password='test', fullname='Organiser'
        )

    records = [
        {
            'email': 'speaker1@example.com',
            'full_name': 'Test Speaker',
            'biography': 'Bio',
            'avatar_url': 'https://example.com/photo.png',
        },
    ]

    with (
        patch('eventyay.base.services.talkimport.requests.get', return_value=mock_response),
        patch.object(User, 'process_image'),
    ):
        result = import_speaker_records(_event, records, acting_user)

    assert result['created'] == 1
    assert result['skipped'] == 0

    user, profile = _imported(_event, 'speaker1@example.com')
    assert profile.has_own_photo
    assert not user.avatar


@pytest.mark.django_db
def test_import_speaker_records_fallback_avatar(_event):
    """When avatar download fails, external URL is stored in profile."""
    import requests as req

    with scopes_disabled():
        acting_user = User.objects.create_user(
            email='orga2@example.com', password='test', fullname='Organiser'
        )

    records = [
        {
            'email': 'speaker2@example.com',
            'full_name': 'Fallback Speaker',
            'biography': 'Bio',
            'avatar_url': 'https://dead-server.example.com/photo.png',
        },
    ]

    with patch(
        'eventyay.base.services.talkimport.requests.get',
        side_effect=req.exceptions.ConnectionError('timeout'),
    ):
        result = import_speaker_records(_event, records, acting_user)

    assert result['created'] == 1

    with scopes_disabled():
        user = User.objects.get(email='speaker2@example.com')
        assert not user.avatar
        assert user.has_avatar
        assert user.external_avatar_url == 'https://dead-server.example.com/photo.png'


@pytest.mark.django_db
def test_import_speaker_records_no_avatar(_event):
    """Speakers imported without avatar_url have no avatar."""
    with scopes_disabled():
        acting_user = User.objects.create_user(
            email='orga3@example.com', password='test', fullname='Organiser'
        )

    records = [
        {
            'email': 'speaker3@example.com',
            'full_name': 'No Avatar Speaker',
            'biography': 'Bio',
        },
    ]

    result = import_speaker_records(_event, records, acting_user)
    assert result['created'] == 1

    with scopes_disabled():
        user = User.objects.get(email='speaker3@example.com')
        assert not user.avatar
        assert not user.has_avatar


@pytest.mark.django_db
def test_import_speaker_records_keeps_account_details_of_existing_speaker(_event):
    """The imported name and photo belong to the event, not to the account."""
    with scopes_disabled():
        acting_user = User.objects.create_user(email='orga4@example.com', password='test', fullname='Organiser')
        User.objects.create_user(email='speaker4@example.com', password='test', fullname='Account Name')

    records = [
        {
            'email': 'speaker4@example.com',
            'full_name': 'Event Name',
            'biography': 'Bio',
            'avatar_url': 'https://example.com/photo.png',
            'avatar_source': 'Studio',
            'avatar_license': 'CC0',
        },
    ]
    mock_response = _make_mock_response(b'\x89PNG\r\n\x1a\n' + b'\x00' * 100)

    with patch('eventyay.base.services.talkimport.requests.get', return_value=mock_response):
        result = import_speaker_records(_event, records, acting_user)

    assert result['errors'] == []
    user, profile = _imported(_event, 'speaker4@example.com')
    assert (profile.display_name, profile.photo_source, profile.photo_license) == ('Event Name', 'Studio', 'CC0')
    assert profile.has_own_photo
    assert user.fullname == 'Account Name'
    assert not user.avatar
    assert not user.avatar_license


@pytest.mark.django_db
def test_failed_download_does_not_change_another_events_speaker(_event):
    """A dead URL imported for one event leaves the account and other events alone."""
    import requests as req

    with scopes_disabled():
        other = Event.objects.create(
            name='Other',
            slug='othertest',
            date_from=_event.date_from,
            date_to=_event.date_to,
            organizer=_event.organizer,
        )
        profile = _new_profile(_event, 'shared@test.com', 'Shared Speaker')
        other_profile = SpeakerProfile.objects.create(user=profile.user, event=other)

        with patch(
            'eventyay.base.services.talkimport.requests.get',
            side_effect=req.exceptions.ConnectionError('Connection refused'),
        ):
            assert _set_external_avatar_url(profile, 'https://dead-server.example.com/b.jpg') == []

        other_profile.user.refresh_from_db()
        assert other_profile.user.external_avatar_url == ''
        assert not other_profile.has_photo
