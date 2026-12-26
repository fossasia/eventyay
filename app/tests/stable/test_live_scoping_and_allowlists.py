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
