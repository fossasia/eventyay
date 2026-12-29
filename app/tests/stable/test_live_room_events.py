from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from eventyay.features.live.channels import GROUP_ROOM_POLL_ALL_RESULTS
from eventyay.features.live.modules.room import RoomModule


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('name', 'event', 'payload'),
    [
        ('viewer.added', {'_room': '7', '_show_publicly': True, 'user': {'id': '1'}}, {'user': {'id': '1'}}),
        ('viewer.removed', {'_room': '7', '_show_publicly': True, 'user_id': '1'}, {'user_id': '1'}),
        ('stream.change', {'room': '7', 'stream': None}, {'stream': None, 'reload': False}),
        ('stream.will_change', {'room': '7', 'stream': None}, {'stream': None, 'starts_at': None}),
    ],
)
async def test_room_event_preserves_source_room(name, event, payload):
    consumer = MagicMock()
    consumer.send_json = AsyncMock()
    consumer.event.has_permission_async = AsyncMock(return_value=True)
    module = RoomModule(consumer)
    event_type = f'room.{name}'
    await module.dispatch_event({'type': event_type, **event})
    consumer.send_json.assert_awaited_once_with([event_type, {'room': '7', **payload}])


@pytest.mark.asyncio
async def test_leaving_room_unsubscribes_from_early_poll_results():
    consumer = MagicMock()
    consumer.components = {}
    consumer.channel_layer.group_discard = AsyncMock()
    with patch('eventyay.features.live.modules.room.get_polls', AsyncMock(return_value=[])):
        await RoomModule(consumer)._leave_room(MagicMock(pk=7))
    consumer.channel_layer.group_discard.assert_any_await(
        GROUP_ROOM_POLL_ALL_RESULTS.format(id=7), consumer.channel_name
    )
