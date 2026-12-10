import logging

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from django.db import transaction
from django.db.models import Q
from django.utils.timezone import now
from redis.exceptions import RedisError

from eventyay.base.models import Event
from eventyay.base.models.announcement import Announcement


logger = logging.getLogger(__name__)

# Team permissions that may manage announcements on Home. Video moderators could do it from the
# video admin before, and event settings editors are the ones who turn the feature on.
MANAGE_ANNOUNCEMENTS_PERMISSIONS = ('can_change_event_settings', 'can_video_moderate')


def is_announcements_enabled(event) -> bool:
    """Return True if the announcements feature is enabled for the event (default False).

    Reads the event settings store, so async callers must wrap it in database_sync_to_async.
    """
    return bool(event.settings.get('announcements_enabled', as_type=bool, default=False))


def is_announcements_enabled_fresh(event) -> bool:
    """Like is_announcements_enabled, for an Event that lives longer than one request.

    A websocket consumer keeps one Event for the whole connection, and hierarkey caches the
    settings on that instance, so a change made from Home would not be seen. Read the setting
    through a new instance instead.
    """
    return is_announcements_enabled(Event.objects.get(pk=event.pk))


def send_to_event_after_commit(event_id, message):
    """Send a channel layer message to everyone connected to the event once the transaction commits.

    The data is already saved at that point, so a channel layer failure is logged instead of
    turning the organizer's request into an error.
    """

    def send():
        try:
            async_to_sync(get_channel_layer().group_send)(f'event.{event_id}', message)
        except (RedisError, OSError):
            # Redis being down or unreachable; anything else is a bug and should surface.
            logger.exception('Could not send %s to connected clients of event %s', message['type'], event_id)

    transaction.on_commit(send)


def broadcast_announcement(announcement):
    """Push an announcement change to everyone connected to the event."""
    payload = announcement.serialize_public()
    payload.pop('is_visible')
    send_to_event_after_commit(
        announcement.event_id,
        {
            'type': 'announcement.created_or_updated',
            'announcement': payload,
        },
    )


@database_sync_to_async
def create_announcement(**kwargs):
    return Announcement.objects.create(
        **{key: value for key, value in kwargs.items() if value is not None}
    ).serialize_public()


@database_sync_to_async
def get_announcement(pk, event):
    return Announcement.objects.get(pk=pk, event=event).serialize_public()


@database_sync_to_async
def get_announcements(event, moderator=False, **kwargs):
    announcements = Announcement.objects.filter(event=event)

    if not moderator:
        announcements = announcements.filter(
            Q(show_until__isnull=True) | Q(show_until__gt=now()),
            state=Announcement.States.ACTIVE,
        )
    return [announcement.serialize_public() for announcement in announcements]


@database_sync_to_async
@transaction.atomic
def update_announcement(**kwargs):
    # Lock the row: the Home pages can change the state of the same announcement at the same time.
    announcement = Announcement.objects.select_for_update().get(
        pk=kwargs.pop("id"), event=kwargs.pop("event")
    )
    # Read under the lock, so the caller's broadcast decision matches what was changed.
    was_visible = announcement.is_visible
    permitted_fields = {
        field.name
        for field in Announcement._meta.get_fields()
        if field.name not in ("id", "event")
    }
    new_state = kwargs.pop("state", None)
    if new_state and new_state in announcement.allowed_states:
        announcement.state = new_state
    for key, value in kwargs.items():
        if key in permitted_fields:
            setattr(announcement, key, value)
    announcement.save()
    announcement.refresh_from_db()
    return was_visible, announcement.serialize_public()
