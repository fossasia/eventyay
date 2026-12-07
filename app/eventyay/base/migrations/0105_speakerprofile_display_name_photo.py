import logging
import re
from pathlib import Path

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import migrations, models
from django_scopes import scopes_disabled

import eventyay.base.models.profile
from eventyay.common.text.path import path_with_hash


logger = logging.getLogger(__name__)

BATCH_SIZE = 500


def _safe_part(value, fallback):
    return re.sub(r'[^A-Za-z0-9_-]', '', value or '') or fallback


def _copy_photo(avatar_name, event_slug, user_code):
    """Copy an account photo into a new per-event file and return its name."""
    try:
        with default_storage.open(avatar_name, 'rb') as fh:
            content = fh.read()
    except (FileNotFoundError, OSError):
        logger.warning('Speaker photo %s is missing; profile keeps no photo', avatar_name)
        return None
    extension = Path(avatar_name).suffix
    event_part = _safe_part(event_slug, 'event')
    code_part = _safe_part(user_code, 'speaker')
    name = path_with_hash(f'{event_part}/{code_part}{extension}', base_path='speaker_photos')
    return default_storage.save(name, ContentFile(content))


def copy_account_data_to_profiles(apps, schema_editor):
    SpeakerProfile = apps.get_model('base', 'SpeakerProfile')
    fields = ['display_name', 'photo', 'photo_source', 'photo_license']
    batch = []
    # Files copied for the batch that is not saved yet. If that batch fails,
    # they are deleted so a re-run does not leave unreferenced copies.
    pending_files = []
    try:
        with scopes_disabled():
            profiles = (
                SpeakerProfile.objects.filter(user__isnull=False)
                .select_related('user', 'event')
                .order_by('pk')
            )
            for profile in profiles.iterator(chunk_size=BATCH_SIZE):
                user = profile.user
                changed = False
                for target, value in (
                    ('display_name', user.fullname),
                    ('photo_source', user.avatar_source),
                    ('photo_license', user.avatar_license),
                ):
                    if not getattr(profile, target) and value:
                        setattr(profile, target, value)
                        changed = True
                avatar_name = user.avatar.name if user.avatar else ''
                if not profile.photo and avatar_name and avatar_name != 'False':
                    copied = _copy_photo(avatar_name, profile.event.slug, user.code)
                    if copied:
                        pending_files.append(copied)
                        profile.photo = copied
                        changed = True
                if not changed:
                    continue
                batch.append(profile)
                if len(batch) >= BATCH_SIZE:
                    SpeakerProfile.objects.bulk_update(batch, fields)
                    batch, pending_files = [], []
            if batch:
                SpeakerProfile.objects.bulk_update(batch, fields)
                batch, pending_files = [], []
    except BaseException:
        for name in pending_files:
            try:
                default_storage.delete(name)
            except OSError:
                logger.warning('Could not delete unsaved speaker photo copy %s', name)
        raise


class Migration(migrations.Migration):
    # Copying files can take a while on large installs. Each batch commits on
    # its own; the field checks above make a re-run continue where it stopped.
    atomic = False

    dependencies = [
        ('base', '0104_remove_user_get_gravatar'),
    ]

    operations = [
        migrations.AddField(
            model_name='speakerprofile',
            name='display_name',
            field=models.CharField(blank=True, max_length=255, null=True, verbose_name='Name'),
        ),
        migrations.AddField(
            model_name='speakerprofile',
            name='photo',
            field=models.ImageField(blank=True, null=True, upload_to=eventyay.base.models.profile.speaker_photo_path, verbose_name='Speaker photo'),
        ),
        migrations.AddField(
            model_name='speakerprofile',
            name='photo_license',
            field=models.TextField(blank=True, null=True, verbose_name='Speaker photo license'),
        ),
        migrations.AddField(
            model_name='speakerprofile',
            name='photo_source',
            field=models.TextField(blank=True, null=True, verbose_name='Speaker photo source'),
        ),
        migrations.AddField(
            model_name='speakerprofile',
            name='photo_thumbnail',
            field=models.ImageField(blank=True, null=True, upload_to='speaker_photos/'),
        ),
        migrations.AddField(
            model_name='speakerprofile',
            name='photo_thumbnail_tiny',
            field=models.ImageField(blank=True, null=True, upload_to='speaker_photos/'),
        ),
        migrations.AddField(
            model_name='speakerprofile',
            name='removed_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(copy_account_data_to_profiles, migrations.RunPython.noop),
    ]
