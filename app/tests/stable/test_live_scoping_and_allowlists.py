from types import SimpleNamespace

from eventyay.base.models.auth import User
from eventyay.base.services.poll import ALLOWED_POLL_UPDATE_FIELDS
from eventyay.base.services.question import ALLOWED_QUESTION_UPDATE_FIELDS


def test_get_role_grants_does_not_mutate_cached_event_set():
    u = User()
    u._grant_cache = {'event': {'base'}, 42: {'room_mod'}}
    assert u.get_role_grants(room=SimpleNamespace(id=42)) == {'base', 'room_mod'}
    assert u._grant_cache['event'] == {'base'}


def test_poll_and_question_update_allowlists_block_internal_fields():
    for forbidden in ('id', 'pk', 'room', 'room_id', 'event', 'event_id'):
        assert forbidden not in ALLOWED_POLL_UPDATE_FIELDS
        assert forbidden not in ALLOWED_QUESTION_UPDATE_FIELDS


def test_update_question_preserves_explicit_moderator():
    from unittest.mock import MagicMock, patch
    from eventyay.base.services.question import update_question

    q = MagicMock(state='open', moderator=None)
    q.serialize_public.return_value = {'ok': True}
    mod = SimpleNamespace(pk=9)
    with patch('eventyay.base.services.question.RoomQuestion.objects.get', return_value=q):
        res = update_question.__wrapped__(id=1, room=SimpleNamespace(pk=2), state='approved', moderator=mod, pk=999)
    assert res == {'ok': True}
    assert q.state == 'approved'
    assert q.moderator is mod
    q.save.assert_called_once()
