from types import SimpleNamespace

from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async

from eventyay.base.models import User
from eventyay.base.services.announcement import (
    create_announcement,
    get_announcement,
    get_announcements,
    update_announcement,
)
from eventyay.base.services.event_announcements import can_manage
from eventyay.base.services.event_announcements import enabled as is_announcements_enabled
from eventyay.core.permissions import Permission
from eventyay.features.live.channels import GROUP_EVENT
from eventyay.features.live.decorators import command, event
from eventyay.features.live.modules.base import BaseModule


announcements_enabled_async = sync_to_async(is_announcements_enabled)


def can_manage_platform_announcements(event, user_id, session_key):
    user = User.objects.filter(pk=user_id, is_active=True).first()
    request = SimpleNamespace(session=SimpleNamespace(session_key=session_key)) if session_key else None
    return user is not None and can_manage(event, user, request)


class AnnouncementModule(BaseModule):
    prefix = "announcement"

    async def can_manage_announcements(self):
        consumer = self.consumer
        if not consumer.user:
            return False
        if consumer.platform_user is not None:
            return await database_sync_to_async(can_manage_platform_announcements)(
                consumer.event, consumer.platform_user.pk, consumer.session_key,
            )
        return consumer.is_organizer is True and await consumer.event.has_permission_async(
            user=consumer.user, permission=Permission.EVENT_ANNOUNCE,
        )

    @command("create")
    async def create_announcement(self, body):
        if not await announcements_enabled_async(self.consumer.event):
            await self.consumer.send_error(code="announcements.disabled")
            return

        if not await self.can_manage_announcements():
            await self.consumer.send_error(code="auth.denied")
            return

        announcement = await create_announcement(
            event=self.consumer.event,
            text=body.get("text"),
            show_until=body.get("show_until"),
            is_active=body.get("is_active"),
        )

        await self.consumer.send_success({"announcement": announcement})
        if announcement.pop("is_visible"):
            await self.consumer.channel_layer.group_send(
                GROUP_EVENT.format(id=self.consumer.event.id),
                {
                    "type": "announcement.created_or_updated",
                    "announcement": announcement,
                },
            )

    @command("update")
    async def update_announcement(self, body):
        if not await announcements_enabled_async(self.consumer.event):
            await self.consumer.send_error(code="announcements.disabled")
            return

        if not await self.can_manage_announcements():
            await self.consumer.send_error(code="auth.denied")
            return

        old_announcement = await get_announcement(
            body.get("id"), event=self.consumer.event.id
        )
        new_announcement = await update_announcement(
            event=self.consumer.event.id, **body
        )

        await self.consumer.send_success({"announcement": new_announcement})

        if old_announcement.pop("is_visible") or new_announcement.pop("is_visible"):
            await self.consumer.channel_layer.group_send(
                GROUP_EVENT.format(id=self.consumer.event.id),
                {
                    "type": "announcement.created_or_updated",
                    "announcement": new_announcement,
                },
            )

    @command("list")
    async def list_announcements(self, body):
        if not await announcements_enabled_async(self.consumer.event):
            await self.consumer.send_error(code="announcements.disabled")
            return

        if not await self.can_manage_announcements():
            await self.consumer.send_error(code="auth.denied")
            return

        announcements = await get_announcements(
            event=self.consumer.event.id,
            moderator=True,
        )
        await self.consumer.send_success(announcements)

    @event("created_or_updated")
    async def push_announce(self, body):
        if not await announcements_enabled_async(self.consumer.event):
            return
        await self.consumer.send_json(
            [
                "announcement.created_or_updated",
                body.get("announcement"),
            ]
        )
