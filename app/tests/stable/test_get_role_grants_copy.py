from types import SimpleNamespace

from eventyay.base.models.auth import User


def test_get_role_grants_does_not_mutate_cached_event_set():
    u = User()
    u._grant_cache = {'event': {'base'}, 42: {'room_mod'}}
    result = u.get_role_grants(room=SimpleNamespace(id=42))
    assert result == {'base', 'room_mod'}
    assert u._grant_cache['event'] == {'base'}
