from eventyay.features.live.decorators import event
from eventyay.features.live.modules.base import BaseModule


class AnnouncementModule(BaseModule):
    prefix = "announcement"

    @event("created_or_updated")
    async def push_announce(self, body):
        # No setting check here: this runs once per connected client, and only events with
        # announcements enabled send this message (the Home pages check it). The ticket was
        # checked when the client connected.
        announcement = body.get("announcement")
        if body.get("is_new") and self.consumer.is_registered_attendee:
            announcement = {**announcement, "notify": True}
        await self.consumer.send_json(["announcement.created_or_updated", announcement])
