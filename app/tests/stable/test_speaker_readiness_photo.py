import io

import pytest
from django.core.files.base import ContentFile
from django.test import Client
from django_scopes import scope
from PIL import Image

from eventyay.base.models import SpeakerProfile, User
from eventyay.base.models.profile import profiles_without_photo


def _png_bytes(color='red'):
    buffer = io.BytesIO()
    Image.new('RGB', (16, 16), color=color).save(buffer, format='PNG')
    return buffer.getvalue()


@pytest.fixture(autouse=True)
def media_root(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)


@pytest.fixture
def orga_client(client: Client, user: User, team) -> Client:
    team.can_change_submissions = True
    team.is_reviewer = False
    team.save()
    client.force_login(user)
    return client


def _speaker(event, name: str) -> SpeakerProfile:
    # The account has no default photo, as in the report.
    user = User.objects.create_user(email=f'{name.lower()}@example.org', password='x', fullname=name)
    return SpeakerProfile.objects.create(event=event, user=user)


def _give_event_photo(profile: SpeakerProfile, color: str):
    profile.photo.save(f'{color}.png', ContentFile(_png_bytes(color)), save=True)


def _list_names(response) -> list[str]:
    return sorted(profile.user.fullname for profile in response.context['speakers'])


@pytest.mark.django_db
def test_missing_photo_uses_event_photo_not_account_avatar(orga_client, event):
    with scope(event=event):
        speakers = [_speaker(event, name) for name in ('Ada', 'Bea', 'Cy', 'Dee')]
        for profile, color in zip(speakers[:3], ('red', 'green', 'blue')):
            _give_event_photo(profile, color)
        assert all(not profile.user.avatar for profile in speakers)

        missing = profiles_without_photo(SpeakerProfile.objects.filter(event=event))
        assert [p.user.fullname for p in missing] == ['Dee']

    response = orga_client.get(event.orga_urls.speakers, {'readiness': 'missing_profile_image'})
    assert response.status_code == 200
    assert _list_names(response) == ['Dee']

    with scope(event=event):
        _give_event_photo(speakers[3], 'yellow')
        assert not profiles_without_photo(SpeakerProfile.objects.filter(event=event)).exists()

    response = orga_client.get(event.orga_urls.speakers, {'readiness': 'missing_profile_image'})
    assert _list_names(response) == []


@pytest.mark.django_db
def test_single_sign_on_photo_counts_as_photo(event):
    with scope(event=event):
        profile = _speaker(event, 'Eve')
        profile.user.profile = {'avatar': {'url': 'https://example.org/eve.png'}}
        profile.user.save()

        assert profile.has_photo
        assert not profiles_without_photo(SpeakerProfile.objects.filter(event=event)).exists()


@pytest.mark.django_db
def test_dashboard_missing_photo_count(orga_client, event):
    with scope(event=event):
        speakers = [_speaker(event, name) for name in ('Ada', 'Bea', 'Cy', 'Dee')]
        for profile, color in zip(speakers[:3], ('red', 'green', 'blue')):
            _give_event_photo(profile, color)

    response = orga_client.get(event.orga_urls.base)
    assert response.status_code == 200
    assert response.context['speaker_readiness']['missing_profile_image'] == 1
