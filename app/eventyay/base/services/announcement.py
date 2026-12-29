import logging

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from django.db import transaction
from django.db.models import Q
from django.utils.timezone import now
from django_scopes import scope
from redis.exceptions import RedisError

from eventyay.base.models import Event, Order, OrderPosition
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


def broadcast_announcement(announcement, is_new=False):
    """Push an announcement change to everyone connected to the event.

    Pass is_new when it was just activated, so registered attendees get a browser notification.
    """
    payload = announcement.serialize_public()
    payload.pop('is_visible')
    send_to_event_after_commit(
        announcement.event_id,
        {
            'type': 'announcement.created_or_updated',
            'announcement': payload,
            'is_new': is_new,
        },
    )


def visible_announcements(event):
    """Return the announcements that attendees of the event can currently see, newest first."""
    return Announcement.objects.filter(
        Q(show_until__isnull=True) | Q(show_until__gt=now()),
        event=event,
        state=Announcement.States.ACTIVE,
    ).order_by('-timestamp')


def is_registered_attendee(user, event) -> bool:
    """Return True if the user has a valid ticket for the event, free tickets included.

    user_has_event_ticket is stricter: it only counts the tickets that open the video area.
    """
    if not user or not user.is_authenticated or not user.email:
        return False
    with scope(organizer=event.organizer, event=event):
        return OrderPosition.objects.filter(
            Q(order__email__iexact=user.email) | Q(attendee_email__iexact=user.email),
            order__event=event,
            order__status=Order.STATUS_PAID,
            product__admission=True,
            addon_to__isnull=True,
        ).exists()


def can_get_notifications(user, event) -> bool:
    """Return True if browser notifications about announcements of the event may go to the user."""
    if not user.is_authenticated or not is_announcements_enabled(event):
        return False
    # None means never saved, which counts as on. The browser permission is still needed.
    return user.desktop_notifications_enabled is not False and is_registered_attendee(user, event)


@database_sync_to_async
def get_announcements(event):
    with scope(event=event):
        return [announcement.serialize_public() for announcement in visible_announcements(event)]
