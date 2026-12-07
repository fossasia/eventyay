import logging

from django.core.cache import cache
from django.dispatch import receiver
from django.utils.timezone import now
from django_scopes import scopes_disabled
from PIL import UnidentifiedImageError

from eventyay.base.models import SpeakerProfile, User
from eventyay.base.models.auth_token import UserApiToken
from eventyay.base.services.stale_cache import bump_schedule_cache_version_on_commit
from eventyay.base.signals import periodic_task
from eventyay.celery_app import app
from eventyay.common.image import create_thumbnail, get_thumbnail_field_name, is_svg_filename
from eventyay.common.signals import minimum_interval


logger = logging.getLogger(__name__)


AVATAR_THUMB_ENQUEUE_TTL = 60
AVATAR_THUMB_BATCH = 200


def enqueue_missing_avatar_thumbnails(event_id, user_ids):
    """Queue missing avatar thumbs off the request path, at most once per minute per event."""
    ids = list(dict.fromkeys(int(pk) for pk in user_ids if pk))
    if not event_id or not ids:
        return
    lock_key = f'eagenda:enqueue-avatar-thumbs:{event_id}'
    if not cache.add(lock_key, 1, AVATAR_THUMB_ENQUEUE_TTL):
        return
    for offset in range(0, len(ids), AVATAR_THUMB_BATCH):
        ensure_avatar_thumbnails.delay(ids[offset : offset + AVATAR_THUMB_BATCH])


@app.task(name='eventyay.person.ensure_avatar_thumbnails')
def ensure_avatar_thumbnails(user_ids):
    ids = list(dict.fromkeys(int(pk) for pk in (user_ids or []) if pk))[:AVATAR_THUMB_BATCH]
    if not ids:
        return
    created = False
    for user in User.objects.filter(pk__in=ids):
        avatar_name = str(getattr(user.avatar, 'name', '') or '')
        if not avatar_name or avatar_name == 'False':
            continue
        if is_svg_filename(avatar_name):
            continue
        for size in ('tiny', 'default'):
            field_name = get_thumbnail_field_name(user.avatar, size)
            stored = getattr(user, field_name, None)
            if stored and stored.name and stored.name.lower().endswith('.webp'):
                continue
            if stored and stored.name:
                stored.delete(save=False)
            try:
                thumbnail = create_thumbnail(user.avatar, size)
            except (OSError, ValueError, UnidentifiedImageError) as exc:
                logger.warning(
                    'Failed to create %s avatar thumbnail for user %s: %s',
                    size,
                    user.pk,
                    exc,
                )
                continue
            if thumbnail:
                created = True
    if created:
        with scopes_disabled():
            event_ids = list(
                SpeakerProfile.objects.filter(user_id__in=ids)
                .values_list('event_id', flat=True)
                .distinct()
            )
        for event_id in event_ids:
            bump_schedule_cache_version_on_commit(event_id)


def enqueue_missing_photo_thumbnails(event_id, profile_ids):
    """Queue missing speaker photo thumbs off the request path, at most once per minute per event."""
    ids = list(dict.fromkeys(int(pk) for pk in profile_ids if pk))
    if not event_id or not ids:
        return
    lock_key = f'eagenda:enqueue-photo-thumbs:{event_id}'
    if not cache.add(lock_key, 1, AVATAR_THUMB_ENQUEUE_TTL):
        return
    for offset in range(0, len(ids), AVATAR_THUMB_BATCH):
        ensure_speaker_photo_thumbnails.delay(ids[offset : offset + AVATAR_THUMB_BATCH])


@app.task(name='eventyay.person.ensure_speaker_photo_thumbnails')
def ensure_speaker_photo_thumbnails(profile_ids):
    ids = list(dict.fromkeys(int(pk) for pk in (profile_ids or []) if pk))[:AVATAR_THUMB_BATCH]
    if not ids:
        return
    with scopes_disabled():
        profiles = list(SpeakerProfile.objects.filter(pk__in=ids).select_related('event'))
        for profile in profiles:
            if not profile.needs_photo_thumbnails():
                continue
            for size in ('tiny', 'default'):
                stored = getattr(profile, get_thumbnail_field_name(profile.photo, size), None)
                if stored and stored.name and stored.name.lower().endswith('.webp'):
                    continue
                try:
                    create_thumbnail(profile.photo, size)
                except (OSError, ValueError, UnidentifiedImageError) as exc:
                    logger.warning(
                        'Failed to create %s photo thumbnail for speaker profile %s: %s',
                        size,
                        profile.pk,
                        exc,
                    )


@receiver(signal=periodic_task)
@minimum_interval(minutes_after_success=60)
def run_update_check(sender, **kwargs):
    UserApiToken.objects.filter(expires__lt=now()).delete()
