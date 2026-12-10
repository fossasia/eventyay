import logging

from channels.db import database_sync_to_async

from eventyay.base.services.announcement import (
    create_announcement,
    get_announcement,
    get_announcements,
    is_announcements_enabled_fresh,
    update_announcement,
)
from eventyay.core.permissions import Permission
from eventyay.features.live.channels import GROUP_EVENT
from eventyay.features.live.decorators import command, event, require_event_permission
from eventyay.features.live.modules.base import BaseModule


logger = logging.getLogger(__name__)


async def announcements_enabled_async(event) -> bool:
    return await database_sync_to_async(is_announcements_enabled_fresh)(event)


class AnnouncementModule(BaseModule):
    prefix = "announcement"

    @command("create")
    @require_event_permission(Permission.EVENT_ANNOUNCE)
    async def create_announcement(self, body):
        if not await announcements_enabled_async(self.consumer.event):
            await self.consumer.send_error(code="announcements.disabled")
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
    @require_event_permission(Permission.EVENT_ANNOUNCE)
    async def update_announcement(self, body):
        if not await announcements_enabled_async(self.consumer.event):
            await self.consumer.send_error(code="announcements.disabled")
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
    @require_event_permission(Permission.EVENT_ANNOUNCE)
    async def list_announcements(self, body):
        if not await announcements_enabled_async(self.consumer.event):
            await self.consumer.send_error(code="announcements.disabled")
            return

        announcements = []
        is_moderator = await self.consumer.event.has_permission_async(
            user=self.consumer.user,
            permission=Permission.EVENT_ANNOUNCE,
        )
        announcements = await get_announcements(
            event=self.consumer.event.id,
            moderator=is_moderator,
        )
        await self.consumer.send_success(announcements)

    @event("created_or_updated")
    async def push_announce(self, body):
        # No setting check here: this runs once per connected client, and only events with
        # announcements enabled send this message (the Home pages and the commands above check it).
        await self.consumer.send_json(
            [
                "announcement.created_or_updated",
                body.get("announcement"),
            ]
        )
