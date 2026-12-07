import logging
from pathlib import Path

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import migrations
from django_scopes import scopes_disabled

from eventyay.common.text.path import path_with_hash


logger = logging.getLogger(__name__)

BATCH_SIZE = 500


def _copy_photo(avatar_name, event_slug, user_code):
    """Copy an account photo into a new per-event file and return its name."""
    try:
        with default_storage.open(avatar_name, 'rb') as fh:
            content = fh.read()
    except (FileNotFoundError, OSError):
        logger.warning('Speaker photo %s is missing; profile keeps no photo', avatar_name)
        return None
    extension = Path(avatar_name).suffix
    name = path_with_hash(f'{event_slug}/{user_code or "speaker"}{extension}', base_path='speaker_photos')
    return default_storage.save(name, ContentFile(content))


def copy_account_data_to_profiles(apps, schema_editor):
    SpeakerProfile = apps.get_model('base', 'SpeakerProfile')
    fields = ['display_name', 'photo', 'photo_source', 'photo_license']
    batch = []
    with scopes_disabled():
        profiles = (
            SpeakerProfile.objects.filter(user__isnull=False)
            .select_related('user', 'event')
            .order_by('pk')
        )
        for profile in profiles.iterator(chunk_size=BATCH_SIZE):
            user = profile.user
            if not profile.display_name:
                profile.display_name = user.fullname
            if not profile.photo_source:
                profile.photo_source = user.avatar_source
            if not profile.photo_license:
                profile.photo_license = user.avatar_license
            avatar_name = user.avatar.name if user.avatar else ''
            if not profile.photo and avatar_name and avatar_name != 'False':
                copied = _copy_photo(avatar_name, profile.event.slug, user.code)
                if copied:
                    profile.photo = copied
            batch.append(profile)
            if len(batch) >= BATCH_SIZE:
                SpeakerProfile.objects.bulk_update(batch, fields)
                batch = []
        if batch:
            SpeakerProfile.objects.bulk_update(batch, fields)


class Migration(migrations.Migration):
    dependencies = [
        ('base', '0105_speakerprofile_display_name_photo'),
    ]

    operations = [
        migrations.RunPython(copy_account_data_to_profiles, migrations.RunPython.noop),
    ]
