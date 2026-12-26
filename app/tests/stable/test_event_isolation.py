from datetime import timedelta

import pytest
from django.core.cache import cache
from django.test import override_settings
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Event, EventLock
from eventyay.base.services import locking
from eventyay.talk_rules.tracks import get_allowed_tracks


def test_track_permissions_are_limited_to_the_requested_event(event, organizer, team, user):
    other = Event.objects.create(organizer=organizer, name='Other', slug='other', date_from=event.date_from)
    team.is_reviewer = True
    team.save(update_fields=['is_reviewer'])
    with scope(event=[event, other]):
        local = event.tracks.create(name='Local')
        remote = other.tracks.create(name='Remote')
        team.limit_tracks.add(remote)
        assert get_allowed_tracks(event, user, reviewers_only=True) == set()

        team.limit_tracks.add(local)
        assert get_allowed_tracks(event, user, reviewers_only=True) == {local}
        assert get_allowed_tracks(other, user, reviewers_only=True) == {remote}

        team.limit_tracks.clear()
        assert get_allowed_tracks(event, user, reviewers_only=True) is None


@override_settings(
    CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'isolation'}}
)
def test_event_cache_isolates_keys_and_invalidation():
    first = Event(pk=1).cache
    second = Event(pk=2).cache
    values = {'schedule': 'private', 'speakers': 'list', 'room': 'hall'}
    first.set_many(values)
    second.set('schedule', 'public')
    assert first.get_many([*values, 'missing']) == values
    assert cache.get('schedule') is None
    first.delete_many(['schedule', 'speakers'])
    assert first.get_many(list(values)) == {'room': 'hall'}
    assert second.get('schedule') == 'public'

    long_key = 'schedule' * 100
    first.set(long_key, 'draft')
    second.set(long_key, 'published')
    assert first.get(long_key) == 'draft'
    assert second.get(long_key) == 'published'
    first.delete(long_key)
    assert first.get_or_set(long_key, 'first') == 'first'
    assert first.get_or_set(long_key, 'second') == 'first'
    first.clear()
    assert first.get_many(list(values)) == {}
    assert first.get(long_key) is None
    assert second.get('schedule') == 'public'
    assert second.get(long_key) == 'published'


@override_settings(HAS_REDIS=False)
def test_event_booking_lock_is_exclusive_and_released_on_failure(event, organizer):
    with scope(event=event):
        contender = Event.objects.get(pk=event.pk)
        other = Event.objects.create(name='Other', organizer=organizer, slug='other', date_from=event.date_from)
        with pytest.raises(ValueError, match='booking failed'), event.lock(), other.lock():
            with pytest.raises(locking.LockTimeoutException):
                locking.lock_event(contender)
            raise ValueError('booking failed')
        with contender.lock():
            assert EventLock.objects.filter(event=event.pk).exists()


@override_settings(HAS_REDIS=False)
def test_expired_lock_owner_cannot_release_successor(event):
    with scope(event=event):
        successor = Event.objects.get(pk=event.pk)
        locking.lock_event(event)
        EventLock.objects.filter(event=event.pk).update(date=now() - timedelta(seconds=locking.LOCK_TIMEOUT + 1))
        with successor.lock():
            with pytest.raises(locking.LockReleaseException):
                locking.release_event(event)
            assert EventLock.objects.filter(event=event.pk).exists()
        assert not EventLock.objects.filter(event=event.pk).exists()
