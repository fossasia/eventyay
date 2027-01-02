import logging

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from django.db import transaction
from django.db.models import Q
from django.utils.timezone import now
from django_scopes import scope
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


def visible_announcements(event):
    """Return the announcements that attendees of the event can currently see, newest first."""
    return Announcement.objects.filter(
        Q(show_until__isnull=True) | Q(show_until__gt=now()),
        event=event,
        state=Announcement.States.ACTIVE,
    ).order_by('-timestamp')


@database_sync_to_async
def get_announcements(event):
    with scope(event=event):
        return [announcement.serialize_public() for announcement in visible_announcements(event)]
