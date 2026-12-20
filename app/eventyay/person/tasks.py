import logging

from django.core.cache import cache
from django.dispatch import receiver
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled
from PIL import UnidentifiedImageError

from eventyay.base.models import Event, SpeakerProfile, User
from eventyay.base.models.auth_token import UserApiToken
from eventyay.base.services.stale_cache import bump_schedule_cache_version_on_commit
from eventyay.base.signals import periodic_task
from eventyay.celery_app import app
from eventyay.common.image import create_thumbnail, get_thumbnail_field_name, is_svg_filename, process_image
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
        ensure_speaker_photo_thumbnails.delay(event_id, ids[offset : offset + AVATAR_THUMB_BATCH])


def enqueue_photo_thumbnails(event_id, profile_id):
    """Queue one profile's missing thumbnails, at most once per minute."""
    if cache.add(f'eagenda:enqueue-photo-thumbs:{event_id}:{profile_id}', 1, AVATAR_THUMB_ENQUEUE_TTL):
        ensure_speaker_photo_thumbnails.delay(event_id, [profile_id])


@app.task(name='eventyay.person.process_speaker_photo')
def process_speaker_photo(event_id, profile_id):
    """Compress a new speaker photo, then build thumbnails from the result.

    Running both steps in one task keeps the thumbnails tied to the final
    photo file, since compression may store the photo under a new name.
    """
    event = Event.objects.filter(pk=event_id).first() if event_id else None
    if not event:
        return
    with scope(event=event):
        profile = SpeakerProfile.objects.filter(event=event, pk=profile_id).first()
        if not profile or not profile.has_own_photo:
            return
        storage = profile.photo.storage

        def store_new_name(original_name, new_name):
            # Only replace the photo this task compressed; a newer edit wins.
            updated = SpeakerProfile.objects.filter(pk=profile.pk, photo=original_name).update(photo=new_name)
            unused = original_name if updated else new_name
            if updated:
                bump_schedule_cache_version_on_commit(event.pk)
            try:
                storage.delete(unused)
            except OSError:
                logger.warning('Could not delete speaker photo %s', unused)
            return bool(updated)

        # Speaker uploads are already encoded at their final resolution and quality.
        if not profile.photo.name.lower().endswith('.webp') and not process_image(
            image=profile.photo, generate_thumbnail=False, on_rename=store_new_name
        ):
            logger.error('Could not process speaker photo %s', profile.photo.name)
    ensure_speaker_photo_thumbnails(event_id, [profile_id])


@app.task(name='eventyay.person.ensure_speaker_photo_thumbnails')
def ensure_speaker_photo_thumbnails(event_id, profile_ids):
    """Create missing photo thumbnails for speaker profiles of one event.

    Only the thumbnail fields are written, and only while the profile still
    has the photo they were made from, so a concurrent edit is never undone.
    """
    ids = list(dict.fromkeys(int(pk) for pk in (profile_ids or []) if pk))[:AVATAR_THUMB_BATCH]
    event = Event.objects.filter(pk=event_id).first() if event_id else None
    if not ids or not event:
        return
    created = False
    with scope(event=event):
        for profile in SpeakerProfile.objects.filter(event=event, pk__in=ids):
            if not profile.needs_photo_thumbnails():
                continue
            photo_name = profile.photo.name
            for size in ('tiny', 'default'):
                field_name = get_thumbnail_field_name(profile.photo, size)
                stored = getattr(profile, field_name, None)
                if stored and stored.name and stored.name.lower().endswith('.webp'):
                    continue
                # create_thumbnail() writes into this same field object, so note
                # the old file before it changes.
                old_name = stored.name if stored and stored.name else None
                old_storage = stored.storage if old_name else None
                try:
                    thumbnail = create_thumbnail(profile.photo, size, save=False)
                except (OSError, ValueError, UnidentifiedImageError) as exc:
                    logger.warning(
                        'Failed to create %s photo thumbnail for speaker profile %s: %s',
                        size,
                        profile.pk,
                        exc,
                    )
                    continue
                if not thumbnail or not thumbnail.name:
                    continue
                updated = SpeakerProfile.objects.filter(pk=profile.pk, photo=photo_name).update(
                    **{field_name: thumbnail.name}
                )
                if not updated:
                    # The photo changed meanwhile; this thumbnail belongs to no one.
                    thumbnail.storage.delete(thumbnail.name)
                    continue
                created = True
                if old_name and old_name != thumbnail.name:
                    old_storage.delete(old_name)
    if created:
        bump_schedule_cache_version_on_commit(event.pk)


@app.task(name='eventyay.person.process_user_profile_picture')
def process_user_profile_picture(user_id, processed_name=None):
    """Compress a user's profile picture and build its thumbnails safely.

    Writes only the relevant image column(s) conditionally on ``profile_picture``
    still matching the value read by this task, so concurrent account edits and
    newer photo uploads are never overwritten.
    """
    if not user_id:
        return
    with scopes_disabled():
        user = User.objects.filter(pk=user_id).first()
        if not user or not user.has_profile_picture:
            return
        storage = user.profile_picture.storage
        stale = False

        def store_new_name(original_name, new_name):
            nonlocal stale
            updated = User.objects.filter(pk=user.pk, profile_picture=original_name).update(
                profile_picture=new_name
            )
            unused = original_name if updated else new_name
            if not updated:
                stale = True
            try:
                storage.delete(unused)
            except OSError:
                logger.warning('Could not delete profile picture %s', unused)
            return bool(updated)

        # A speaker photo copied to the account is already processed. Match its
        # name so a subsequent account upload still receives normal processing.
        if user.profile_picture.name != processed_name and not process_image(
            image=user.profile_picture, generate_thumbnail=False, on_rename=store_new_name
        ):
            logger.error('Could not process profile picture %s', user.profile_picture.name)
            return
        if stale:
            return

        photo_name = user.profile_picture.name
        if not photo_name or is_svg_filename(photo_name):
            if photo_name and (user.profile_picture_thumbnail or user.profile_picture_thumbnail_tiny):
                User.objects.filter(pk=user.pk, profile_picture=photo_name).update(
                    profile_picture_thumbnail=None,
                    profile_picture_thumbnail_tiny=None,
                )
            return

        for size in ('tiny', 'default'):
            field_name = get_thumbnail_field_name(user.profile_picture, size)
            stored = getattr(user, field_name, None)
            old_name = stored.name if stored is not None else None
            old_storage = stored.storage if old_name else None
            try:
                thumbnail = create_thumbnail(user.profile_picture, size, save=False)
            except (OSError, ValueError, UnidentifiedImageError) as exc:
                logger.warning(
                    'Failed to create %s profile picture thumbnail for user %s: %s',
                    size,
                    user.pk,
                    exc,
                )
                continue
            if not thumbnail or not thumbnail.name:
                continue
            updated = User.objects.filter(pk=user.pk, profile_picture=photo_name, **{field_name: old_name}).update(
                **{field_name: thumbnail.name}
            )
            if not updated:
                try:
                    thumbnail.storage.delete(thumbnail.name)
                except OSError:
                    logger.warning('Could not delete unused profile picture thumbnail %s', thumbnail.name)
                continue
            if old_name and old_name != thumbnail.name:
                try:
                    old_storage.delete(old_name)
                except OSError:
                    logger.warning('Could not delete old profile picture thumbnail %s', old_name)


@receiver(signal=periodic_task)
@minimum_interval(minutes_after_success=60)
def run_update_check(sender, **kwargs):
    UserApiToken.objects.filter(expires__lt=now()).delete()
