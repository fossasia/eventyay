import logging

from django.core.exceptions import ValidationError

from eventyay.base.models.poll import Poll
from eventyay.base.services.chat import ChatService, get_channel
from eventyay.base.services.poll import (
    create_poll,
    delete_poll,
    get_poll,
    get_polls,
    pin_poll,
    unpin_poll,
    update_poll,
    vote_on_poll,
)
from eventyay.core.permissions import Permission
from eventyay.features.live.channels import (
    GROUP_CHAT,
    GROUP_ROOM_POLL_ALL_RESULTS,
    GROUP_ROOM_POLL_MANAGE,
    GROUP_ROOM_POLL_READ,
    GROUP_ROOM_POLL_RESULTS,
)
from eventyay.features.live.decorators import command, event, room_action
from eventyay.features.live.modules.base import BaseModule


logger = logging.getLogger(__name__)


def poll_module_is_active(module_config):
    """A poll module stays on unless it is explicitly turned off.

    Rooms created before the editor wrote ``active: true`` store an empty
    config. Kiosk displays and the room sidebar still need those polls.
    """
    if not isinstance(module_config, dict):
        return False
    return module_config.get('active', True) is not False


class PollModule(BaseModule):
    prefix = 'poll'

    def get_group_for_state(self, state):
        return (
            GROUP_ROOM_POLL_MANAGE if state in (Poll.States.DRAFT, Poll.States.ARCHIVED) else GROUP_ROOM_POLL_READ
        ).format(id=self.room.pk)

    @command('create')
    @room_action(permission_required=Permission.ROOM_POLL_MANAGE, module_required='poll')
    async def create_poll(self, body):
        if not poll_module_is_active(self.module_config):
            await self.consumer.send_error('poll.inactive')
            return

        poll = await create_poll(
            room=self.room,
            content=body.get('content'),
            options=body.get('options'),
            state=body.get('state'),
            poll_type=body.get('poll_type'),
        )

        await self.consumer.send_success({'poll': poll})
        group = self.get_group_for_state(poll['state'])
        await self.consumer.channel_layer.group_send(
            group.format(id=self.room.pk),
            {
                'type': 'poll.created_or_updated',
                'room': str(self.room.pk),
                'poll': poll,
            },
        )

    @command('update')
    @room_action(
        permission_required=Permission.ROOM_POLL_MANAGE,
        module_required='poll',
    )
    async def update_poll(self, body):
        if not poll_module_is_active(self.module_config):
            await self.consumer.send_error('poll.inactive')
            return

        try:
            old_poll = await get_poll(body.get('id'), self.room)  # make sure poll exists
        except (Poll.DoesNotExist, ValidationError, ValueError):
            await self.consumer.send_error('poll.not_found', message='Poll not found.')
            return
        body['room'] = self.room
        new_poll = await update_poll(**body)

        await self.consumer.send_success({'poll': new_poll})

        group = self.get_group_for_state(old_poll['state'])
        new_group = self.get_group_for_state(new_poll['state'])
        if group != new_group:
            # we only have two possible groups here. A group change means we send the
            # message to the larger group.
            group = GROUP_ROOM_POLL_READ.format(id=self.room.pk)

        await self.consumer.channel_layer.group_send(
            group.format(id=self.room.pk),
            {
                'type': 'poll.created_or_updated',
                'room': str(self.room.pk),
                'poll': new_poll,
            },
        )

        if new_poll['state'] == Poll.States.OPEN and old_poll['state'] == Poll.States.DRAFT:
            chat_channel = await get_channel(room=self.room)
            if chat_channel:
                await self.consumer.channel_layer.group_send(
                    GROUP_CHAT.format(channel=chat_channel.id),
                    await ChatService(self.consumer.event).create_event(
                        channel=chat_channel,
                        event_type='channel.poll',
                        content={
                            'poll_id': new_poll['id'],
                            'state': new_poll['state'],
                        },
                        sender=self.consumer.user,
                    ),
                )

    @command('delete')
    @room_action(
        permission_required=Permission.ROOM_POLL_MANAGE,
        module_required='poll',
    )
    async def delete_poll(self, body):
        if not poll_module_is_active(self.module_config):
            await self.consumer.send_error('poll.inactive')
            return
        try:
            old_poll = await get_poll(body.get('id'), self.room)
        except (Poll.DoesNotExist, ValidationError, ValueError):
            await self.consumer.send_error('poll.not_found', message='Poll not found.')
            return
        await delete_poll(id=old_poll['id'], room=self.room)
        await self.consumer.send_success({'poll': old_poll['id']})
        group = self.get_group_for_state(old_poll['state'])
        await self.consumer.channel_layer.group_send(
            group.format(id=self.room.pk),
            {
                'type': 'poll.deleted',
                'room': str(self.room.pk),
                'id': old_poll['id'],
            },
        )

    @command('vote')
    @room_action(permission_required=Permission.ROOM_POLL_VOTE, module_required='poll')
    async def vote(self, body):
        if not poll_module_is_active(self.module_config):
            await self.consumer.send_error('poll.inactive')
            return

        try:
            await get_poll(body.get('id'), self.room)
        except (Poll.DoesNotExist, ValidationError, ValueError):
            await self.consumer.send_error('poll.not_found', message='Poll not found.')
            return

        try:
            poll = await vote_on_poll(
                room=body.get('room'),
                pk=body.get('id'),
                user=self.consumer.user,
                options=body.get('options', []),
            )
        except Poll.DoesNotExist:
            await self.consumer.send_error('poll.vote', message='Poll is not open for voting.')
            return
        except Exception:
            logger.warning('Failed to record poll vote', exc_info=True)
            await self.consumer.send_error('poll.vote', message='Could not submit vote.')
            return

        await self.consumer.send_success({'poll': poll})

        poll_results = GROUP_ROOM_POLL_RESULTS.format(id=self.room.pk, poll=poll['id'])
        await self.consumer.channel_layer.group_add(poll_results, self.consumer.channel_name)

        await self.consumer.channel_layer.group_send(
            GROUP_ROOM_POLL_MANAGE.format(id=self.room.pk),
            {
                'type': 'poll.created_or_updated',
                'room': str(self.room.pk),
                'poll': poll,
            },
        )
        await self.consumer.channel_layer.group_send(
            GROUP_ROOM_POLL_ALL_RESULTS.format(id=self.room.pk),
            {
                'type': 'poll.created_or_updated',
                'room': str(self.room.pk),
                'poll': poll,
            },
        )
        await self.consumer.channel_layer.group_send(
            poll_results.format(id=self.room.pk, poll=poll['id']),
            {
                'type': 'poll.created_or_updated',
                'room': str(self.room.pk),
                'poll': poll,
            },
        )

    @command('list')
    @room_action(permission_required=Permission.ROOM_POLL_READ, module_required='poll')
    async def list_polls(self, body):
        if not poll_module_is_active(self.module_config):
            await self.consumer.send_error('poll.inactive')
            return

        is_moderator = await self.consumer.event.has_permission_async(
            user=self.consumer.user,
            room=self.room,
            permission=Permission.ROOM_POLL_MANAGE,
        )
        early_results = is_moderator or await self.consumer.event.has_permission_async(
            user=self.consumer.user,
            room=self.room,
            permission=Permission.ROOM_POLL_EARLY_RESULTS,
        )
        polls = await get_polls(
            room=self.room.id,
            for_user=self.consumer.user,
            moderator=is_moderator,
            early_results=early_results,
        )
        await self.consumer.send_success(polls)

    @command('pin')
    @room_action(permission_required=Permission.ROOM_POLL_MANAGE)
    async def pin_poll(self, body):
        try:
            poll = await get_poll(body.get('id'), self.room)
        except (Poll.DoesNotExist, ValidationError, ValueError):
            await self.consumer.send_error('poll.not_found', message='Poll not found.')
            return
        await pin_poll(pk=poll['id'], room=self.room)
        await self.consumer.send_success({'id': str(poll['id'])})
        group = self.get_group_for_state(poll['state'])
        await self.consumer.channel_layer.group_send(
            group.format(id=self.room.pk),
            {
                'type': 'poll.pinned',
                'room': str(self.room.pk),
                'id': poll['id'],
            },
        )

    @command('unpin')
    @room_action(permission_required=Permission.ROOM_POLL_MANAGE)
    async def unpin_poll(self, body):
        await unpin_poll(room=self.room)
        await self.consumer.send_success()
        group = GROUP_ROOM_POLL_READ
        await self.consumer.channel_layer.group_send(
            group.format(id=self.room.pk),
            {
                'type': 'poll.unpinned',
                'room': str(self.room.pk),
            },
        )

    @event('created_or_updated')
    async def push_poll(self, body):
        await self.consumer.send_json(['poll.created_or_updated', {'poll': body.get('poll')}])

    @event('deleted')
    async def push_delete(self, body):
        await self.consumer.send_json(
            [
                'poll.deleted',
                {'room': body.get('room'), 'id': body.get('id')},
            ]
        )

    @event('pinned')
    async def push_pin(self, body):
        await self.consumer.send_json(
            [
                'poll.pinned',
                {'room': body.get('room'), 'id': body.get('id')},
            ]
        )

    @event('unpinned')
    async def push_unpin(self, body):
        await self.consumer.send_json(
            [
                'poll.unpinned',
                {'room': body.get('room')},
            ]
        )
