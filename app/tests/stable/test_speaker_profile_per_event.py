"""Per-event speaker name and photo on SpeakerProfile (#7990)."""

import importlib
import io
from datetime import timedelta

import pytest
from django.apps import apps
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import DatabaseError, transaction
from django.utils import timezone
from django_scopes import scopes_disabled
from PIL import Image

from eventyay.base.models import Event, SpeakerProfile


migration = importlib.import_module('eventyay.base.migrations.0106_speakerprofile_display_name_photo')


def _png_bytes(color='red', size=(800, 640)):
    buffer = io.BytesIO()
    Image.new('RGB', size, color=color).save(buffer, format='PNG')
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
def create_profile(django_capture_on_commit_callbacks):
    """Create a profile and run its after-commit photo copy."""

    def _create(**kwargs):
        with scopes_disabled(), django_capture_on_commit_callbacks(execute=True):
            profile = SpeakerProfile.objects.create(**kwargs)
        profile.refresh_from_db()
        return profile

    return _create


@pytest.fixture
def speaker(user):
    user.avatar_source = 'Own photo'
    user.avatar_license = 'CC0'
    user.save()
    user.avatar.save('speaker.png', ContentFile(_png_bytes()), save=True)
    return user


@pytest.mark.django_db
def test_new_profile_copies_account_name_and_photo_once(create_profile, speaker, event):
    with scopes_disabled():
        profile = create_profile(user=speaker, event=event)

    assert profile.display_name == 'Test User'
    assert profile.photo_source == 'Own photo'
    assert profile.photo_license == 'CC0'
    assert profile.photo.name
    assert profile.photo.name != speaker.avatar.name
    assert default_storage.exists(profile.photo.name)

    speaker.fullname = 'Renamed Account'
    speaker.save()
    profile.refresh_from_db()
    assert profile.display_name == 'Test User'


@pytest.mark.django_db
def test_one_account_can_hold_different_names_per_event(create_profile, speaker, event, other_event):
    with scopes_disabled():
        first = create_profile(user=speaker, event=event)
        second = create_profile(user=speaker, event=other_event)
        first.display_name = 'Name at first event'
        first.save()
        second.refresh_from_db()
        first.refresh_from_db()

    assert first.display_name == 'Name at first event'
    assert second.display_name == 'Test User'
    speaker.refresh_from_db()
    assert speaker.fullname == 'Test User'


@pytest.mark.django_db
def test_deleting_one_profile_keeps_other_photo_files(
    create_profile, speaker, event, other_event, django_capture_on_commit_callbacks,
):
    with scopes_disabled():
        first = create_profile(user=speaker, event=event)
        second = create_profile(user=speaker, event=other_event)
    first_name, second_name = first.photo.name, second.photo.name
    assert first_name != second_name

    with scopes_disabled(), django_capture_on_commit_callbacks(execute=True):
        first.delete()

    assert not default_storage.exists(first_name)
    assert default_storage.exists(second_name)
    assert default_storage.exists(speaker.avatar.name)


@pytest.mark.django_db
def test_missing_account_photo_file_is_skipped(create_profile, speaker, event):
    default_storage.delete(speaker.avatar.name)
    with scopes_disabled():
        profile = create_profile(user=speaker, event=event)

    assert not profile.photo
    assert profile.display_name == 'Test User'


@pytest.mark.django_db
def test_data_migration_copies_account_data_onto_existing_profiles(speaker, event, other_event):
    with scopes_disabled():
        SpeakerProfile.objects.bulk_create([
            SpeakerProfile(user=speaker, event=event),
            SpeakerProfile(user=speaker, event=other_event),
        ])
        assert not SpeakerProfile.objects.exclude(display_name=None).exists()

        migration.copy_account_data_to_profiles(apps, None)

        profiles = list(SpeakerProfile.objects.filter(user=speaker).order_by('pk'))

    assert [p.display_name for p in profiles] == ['Test User', 'Test User']
    assert all(p.photo_license == 'CC0' for p in profiles)
    names = {p.photo.name for p in profiles}
    assert len(names) == 2
    assert speaker.avatar.name not in names
    assert all(default_storage.exists(name) for name in names)


@pytest.mark.django_db
def test_data_migration_keeps_existing_values_and_skips_missing_files(speaker, event):
    default_storage.delete(speaker.avatar.name)
    with scopes_disabled():
        SpeakerProfile.objects.bulk_create([SpeakerProfile(user=speaker, event=event, display_name='Kept')])

        migration.copy_account_data_to_profiles(apps, None)

        profile = SpeakerProfile.objects.get(user=speaker, event=event)
    assert profile.display_name == 'Kept'
    assert not profile.photo


@pytest.mark.django_db
def test_photo_files_survive_until_the_delete_commits(
    create_profile, speaker, event, django_capture_on_commit_callbacks,
):
    with scopes_disabled():
        profile = create_profile(user=speaker, event=event)
    name = profile.photo.name

    with scopes_disabled(), django_capture_on_commit_callbacks(execute=False) as callbacks:
        profile.delete()
    assert default_storage.exists(name)

    for callback in callbacks:
        callback()
    assert not default_storage.exists(name)


@pytest.mark.django_db
def test_queryset_delete_removes_photo_files(create_profile, speaker, event, django_capture_on_commit_callbacks):
    with scopes_disabled():
        profile = create_profile(user=speaker, event=event)
        name = profile.photo.name
        with django_capture_on_commit_callbacks(execute=True):
            SpeakerProfile.objects.filter(pk=profile.pk).delete()
    assert not default_storage.exists(name)


@pytest.mark.django_db
def test_placeholder_avatar_value_is_not_copied(create_profile, user, event):
    user.avatar = 'False'
    user.save()
    with scopes_disabled():
        profile = create_profile(user=user, event=event)
    assert not profile.photo


@pytest.mark.django_db
def test_unsafe_user_code_stays_inside_the_event_folder(create_profile, speaker, event):
    speaker.code = '../x/y'
    speaker.save()
    with scopes_disabled():
        profile = create_profile(user=speaker, event=event)
    assert profile.photo.name.startswith('speaker_photos/testevent/')
    assert '..' not in profile.photo.name
    assert profile.photo.name.count('/') == 2


@pytest.mark.django_db
def test_data_migration_removes_all_copied_files_when_it_fails(
    speaker, event, other_event, media_root, monkeypatch
):
    with scopes_disabled():
        SpeakerProfile.objects.bulk_create([
            SpeakerProfile(user=speaker, event=event),
            SpeakerProfile(user=speaker, event=other_event),
        ])

    manager_class = type(SpeakerProfile.objects)
    real_bulk_update = manager_class.bulk_update
    calls = []

    def bulk_update_then_fail(self, *args, **kwargs):
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError('database write failed')
        return real_bulk_update(self, *args, **kwargs)

    monkeypatch.setattr(migration, 'BATCH_SIZE', 1)
    monkeypatch.setattr(manager_class, 'bulk_update', bulk_update_then_fail)
    with pytest.raises(RuntimeError):
        migration.copy_account_data_to_profiles(apps, None)

    # The migration is atomic, so the saved first batch rolls back too.
    assert migration.Migration.atomic
    assert len(calls) == 2
    photo_dir = media_root / 'speaker_photos'
    assert not photo_dir.exists() or not any(path.is_file() for path in photo_dir.rglob('*'))



@pytest.mark.django_db
def test_rolled_back_creation_leaves_no_photo_file(speaker, event, media_root, django_capture_on_commit_callbacks):
    with scopes_disabled(), django_capture_on_commit_callbacks(execute=True):
        with pytest.raises(RuntimeError), transaction.atomic():
            SpeakerProfile.objects.create(user=speaker, event=event)
            raise RuntimeError('import row rejected')

    with scopes_disabled():
        assert not SpeakerProfile.objects.filter(user=speaker, event=event).exists()
    photo_dir = media_root / 'speaker_photos'
    assert not photo_dir.exists() or not any(path.is_file() for path in photo_dir.rglob('*'))


@pytest.mark.django_db
def test_photo_copy_uses_the_account_photo_from_creation_time(
    speaker, event, django_capture_on_commit_callbacks
):
    with scopes_disabled(), django_capture_on_commit_callbacks(execute=False) as callbacks:
        profile = SpeakerProfile.objects.create(user=speaker, event=event)
        speaker.avatar.save('replacement.png', ContentFile(_png_bytes(color='blue')), save=True)
    copies = [cb for cb in callbacks if getattr(cb, '__name__', None) == 'copy_initial_photo']
    assert len(copies) == 1
    copies[0]()

    profile.refresh_from_db()
    with profile.photo.open('rb') as fh, Image.open(fh) as image:
        red, green, blue = image.convert('RGB').getpixel((0, 0))
    assert red > 200 and blue < 50


@pytest.mark.django_db
def test_photo_copy_is_deleted_when_saving_its_name_fails(
    speaker, event, media_root, monkeypatch, django_capture_on_commit_callbacks
):
    with scopes_disabled(), django_capture_on_commit_callbacks(execute=False):
        profile = SpeakerProfile.objects.create(user=speaker, event=event)

    def fail(*args, **kwargs):
        raise DatabaseError('update failed')

    monkeypatch.setattr('django.db.models.query.QuerySet.update', fail)
    with pytest.raises(DatabaseError):
        profile.copy_photo_from_user(speaker.avatar.name)

    assert not profile.photo
    assert not list((media_root / 'speaker_photos').rglob('*.*'))


@pytest.mark.django_db
def test_undersized_account_photo_is_not_copied(create_profile, user, event):
    user.avatar.save('tiny.png', ContentFile(_png_bytes(size=(120, 120))), save=True)
    account_photo = user.avatar.name
    with scopes_disabled():
        profile = create_profile(user=user, event=event)

    assert profile.pk
    assert not profile.photo
    user.refresh_from_db()
    assert user.avatar.name == account_photo
    assert default_storage.exists(account_photo)


@pytest.mark.django_db
def test_rectangular_account_photo_is_copied_as_processed_square(create_profile, speaker, event):
    with scopes_disabled():
        profile = create_profile(user=speaker, event=event)

    assert profile.photo.name.endswith('.webp')
    with profile.photo.open('rb') as fh, Image.open(fh) as image:
        assert image.format == 'WEBP'
        assert image.size == (640, 640)
        assert not image.info.get('exif')
    with speaker.avatar.open('rb') as fh, Image.open(fh) as image:
        assert image.size == (800, 640)
