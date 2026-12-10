from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.utils.crypto import salted_hmac
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Announcement, Event, Order, OrderPosition, User


SUBSCRIPTION_SALT = 'event-announcement-subscription'


def session_binding(session_key):
    return salted_hmac(SUBSCRIPTION_SALT, session_key, algorithm='sha256').hexdigest()


def enabled(event):
    legacy = (event.config or {}).get('live_features') or {}
    setting = event.settings.get('announcements_enabled', default=None, as_type=bool)
    return setting if isinstance(setting, bool) else bool(legacy.get('announcements'))


def can_manage(event, user, request=None):
    return user.is_authenticated and user.has_event_permission(
        event.organizer, event, ('can_change_event_settings', 'can_video_moderate'), request=request,
    )


def group(event_id):
    return f'event.announcements.{event_id}'


def publish(event_id, activation=None):
    changed_at = now().timestamp()
    transaction.on_commit(
        lambda: async_to_sync(get_channel_layer().group_send)(
            group(event_id), {
                'type': 'announcements.changed',
                'event_id': event_id,
                'activation': activation,
                'changed_at': changed_at,
            }
        ),
        robust=True,
    )


def active_announcements(event):
    return event.announcements.filter(
        Q(show_until__isnull=True) | Q(show_until__gt=now()),
        state=Announcement.States.ACTIVE,
    )


def visible(event):
    if not enabled(event):
        return []
    with scope(event=event, organizer=event.organizer):
        return [item.serialize_public() for item in active_announcements(event).order_by('-timestamp')]


def has_ticket(event, user):
    if not user.is_authenticated or not user.is_active or not user.email:
        return False
    with scope(event=event, organizer=event.organizer):
        return OrderPosition.objects.filter(
            Q(attendee_email__iexact=user.email)
            | (Q(attendee_email__isnull=True) | Q(attendee_email='')) & Q(order__email__iexact=user.email),
            order__event=event,
            order__status=Order.STATUS_PAID,
            order__testmode=False,
            product__admission=True,
        ).exists()


@transaction.atomic
def transition(event, pk, target):
    with scope(event=event, organizer=event.organizer):
        item = event.announcements.select_for_update().get(pk=pk)
        if target == item.state or target not in item.allowed_states:
            return
        item.state = target
        item.save(update_fields=['state'])
        publish(event.pk, str(item.pk) if item.is_visible else None)


def claim_notification(event_id, item_id, user_id):
    user = User.objects.filter(pk=user_id, notifications_send=True).first()
    event = Event.objects.select_related('organizer').filter(pk=event_id).first()
    if not user or not event or not event.live or not enabled(event) or not has_ticket(event, user):
        return False
    with scope(event=event, organizer=event.organizer):
        if not active_announcements(event).filter(pk=item_id).exclude(dismissed_by=user).exists():
            return False
    return cache.add(f'announcement-delivery:{user_id}:{event_id}:{item_id}', True, timeout=60)
