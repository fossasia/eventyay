from channels.db import database_sync_to_async
from django.db import transaction
from django.db.models import Q
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models.announcement import Announcement
from eventyay.base.services.event_announcements import publish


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
    event = kwargs.pop("event")
    item_id = kwargs.pop("id")
    with scope(event=event):
        announcement = Announcement.objects.select_for_update().get(pk=item_id, event=event)
        old_state = announcement.state
        was_visible = announcement.is_visible
        permitted_fields = {
            field.name
            for field in Announcement._meta.get_fields()
            if field.name in ("text", "show_until")
        }
        new_state = kwargs.pop("state", None)
        if new_state and new_state in announcement.allowed_states:
            announcement.state = new_state
        for key, value in kwargs.items():
            if key in permitted_fields:
                setattr(announcement, key, value)
        announcement.save()
        announcement.refresh_from_db()
        if was_visible or announcement.is_visible:
            activation = old_state == Announcement.States.DRAFT and announcement.is_visible
            publish(announcement.event_id, str(announcement.pk) if activation else None)
        return announcement.serialize_public()
