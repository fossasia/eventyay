import time
from urllib.parse import urlsplit
from uuid import UUID

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.conf import settings
from django.core import signing
from django.utils.crypto import constant_time_compare
from django_scopes import scope

from eventyay.base.models import Event
from eventyay.base.services.event_announcements import (
    MAX_SUBSCRIPTIONS,
    SUBSCRIPTION_SALT,
    claim_notification,
    group,
    session_binding,
    visible,
)


@database_sync_to_async
def snapshot(event_id, user_id, preview):
    event = Event.objects.select_related('organizer').filter(pk=event_id).first()
    items = visible(event) if event and (event.live or preview) else []
    if user_id and items:
        with scope(event=event, organizer=event.organizer):
            dismissed = set(event.announcements.filter(
                pk__in=[item['id'] for item in items], dismissed_by=user_id
            ).values_list('pk', flat=True))
        items = [item for item in items if UUID(item['id']) not in dismissed]
    return items


claim = database_sync_to_async(claim_notification)


@database_sync_to_async
def dismiss(event_id, item_id, user_id):
    event = Event.objects.select_related('organizer').filter(pk=event_id).first()
    if event is None:
        return
    with scope(event=event, organizer=event.organizer):
        item = event.announcements.filter(pk=item_id).first()
        if item:
            item.dismissed_by.add(user_id)


class EventAnnouncementConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        self.subscriptions = {}
        self.previews = set()
        self.initial_items = {}
        headers = dict(self.scope['headers'])
        host = headers.get(b'host', b'')
        if settings.USE_X_FORWARDED_HOST:
            host = headers.get(b'x-forwarded-host', host)
        try:
            self.host = host.decode().lower()
            origin = urlsplit(headers.get(b'origin', b'').decode())
        except ValueError:
            await self.close()
            return
        if origin.scheme not in ('http', 'https') or origin.netloc.lower() != self.host:
            await self.close()
            return
        self.user_id = self.scope['user'].pk
        await self.accept()

    async def disconnect(self, code):
        for event_id in self.subscriptions:
            await self.channel_layer.group_discard(group(event_id), self.channel_name)

    async def receive_json(self, content, **kwargs):
        if not isinstance(content, dict):
            return
        action = content.get('type')
        if action == 'subscribe':
            await self.subscribe(content.get('token'))
            return
        event_id = content.get('event')
        if not isinstance(event_id, str) or event_id not in self.subscriptions or not self.user_id:
            return
        try:
            item_id = str(UUID(str(content.get('id'))))
        except ValueError:
            return
        if action == 'claim':
            deadline = self.subscriptions[event_id].pop(item_id, 0)
            if deadline <= time.time():
                return
            claimed = await claim(event_id, item_id, self.user_id, deadline, preview=event_id in self.previews)
            if claimed and deadline > time.time():
                await self.send_json({'type': 'notify', 'event': event_id, 'id': item_id})
        elif action == 'dismiss':
            await dismiss(event_id, item_id, self.user_id)
            await self.send_json({'type': 'dismissed', 'event': event_id, 'id': item_id})

    async def subscribe(self, token):
        if not isinstance(token, str) or len(token) > 2048 or len(self.subscriptions) >= MAX_SUBSCRIPTIONS:
            return
        try:
            event_id, host, binding = signing.loads(token, salt=SUBSCRIPTION_SALT)
        except (signing.BadSignature, ValueError):
            return
        event_id = str(event_id)
        if host != self.host:
            return
        if binding:
            session_key = self.scope['session'].session_key
            if not session_key or not constant_time_compare(binding, session_binding(session_key)):
                return
            self.previews.add(event_id)
        if event_id in self.subscriptions:
            return
        self.subscriptions[event_id] = {}
        await self.channel_layer.group_add(group(event_id), self.channel_name)
        items = await snapshot(event_id, self.user_id, event_id in self.previews)
        self.initial_items[event_id] = {item['id'] for item in items}
        await self.send_json({'type': 'snapshot', 'event': event_id, 'items': items})

    async def announcements_changed(self, message):
        event_id = str(message['event_id'])
        items = await snapshot(event_id, self.user_id, event_id in self.previews)
        activation = message.get('activation')
        current = time.time()
        deadline = message.get('deadline')
        offers = self.subscriptions[event_id]
        self.subscriptions[event_id] = {item: deadline for item, deadline in offers.items() if deadline > current}
        if (
            activation
            and self.user_id
            and deadline is not None and deadline > current
            and activation not in self.initial_items[event_id]
            and any(item['id'] == activation for item in items)
        ):
            self.subscriptions[event_id][activation] = deadline
        else:
            activation = None
        await self.send_json({'type': 'snapshot', 'event': event_id, 'items': items, 'activation': activation})
