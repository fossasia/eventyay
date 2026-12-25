from unittest.mock import DEFAULT

import pytest
from django.apps import apps
from django.core.cache import cache, caches
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext
from django_scopes import scope
from redis.exceptions import RedisError

from eventyay.base.models import User
from eventyay.base.models.auth import UserQuerySet
from eventyay.base.services.user import (
    _EMAIL_HASH_CACHE_MISS,
    _account_hash_cache_key,
    refresh_account_hash_cache_for_user,
    resolve_account_fields_by_token_ids,
)
from eventyay.eventyay_common.utils import encode_email
from eventyay.person.forms.auth import LoginInfoForm


pytestmark = pytest.mark.django_db

LOCMEM_CACHE = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'account-email-cache-tests',
    }
}


@pytest.fixture(autouse=True)
def isolate_account_cache(settings, mocker):
    settings.CACHES = LOCMEM_CACHE
    cache.clear()
    # The independent Channels callback needs a running event loop.
    mocker.patch('eventyay.base.models.cache.VersionedModel._set_cache_version_sync')


@pytest.mark.parametrize('queue_fails', [True, False])
def test_login_change_publishes_identity_only_on_commit(user, mocker, django_capture_on_commit_callbacks, queue_fails):
    old_email = user.email
    old_password = user.password
    new_email = 'new-login@example.com'
    old_token, new_token = encode_email(old_email), encode_email(new_email)
    old_key, new_key = _account_hash_cache_key(old_token), _account_hash_cache_key(new_token)
    # Prime a hit for the current address and a miss for the attempted address.
    with django_capture_on_commit_callbacks(execute=True):
        original = resolve_account_fields_by_token_ids([old_token, new_token])
    assert set(original) == {old_token}
    enqueue = mocker.patch('eventyay.common.mail.mail_send_task.apply_async')
    invalidate_avatars = mocker.patch('eventyay.common.image.invalidate_speaker_avatar_caches')
    form = LoginInfoForm(
        user=user,
        data={
            'email': new_email,
            'old_password': 'testpass123',
            'password': 'New-Password-123!',
            'password_repeat': 'New-Password-123!',
        },
    )
    assert form.is_valid()

    with django_capture_on_commit_callbacks(execute=True):
        if queue_fails:
            enqueue.side_effect = ConnectionError('broker unavailable')
            with pytest.raises(ConnectionError, match='broker unavailable'):
                form.save()
        else:
            assert form.save()
        assert cache.get(old_key) == original[old_token]
        assert cache.get(new_key) == _EMAIL_HASH_CACHE_MISS

    enqueue.assert_called_once()
    invalidate_avatars.assert_not_called()
    user.refresh_from_db()
    if queue_fails:
        assert user.email == old_email
        assert user.password == old_password
        assert resolve_account_fields_by_token_ids([old_token, new_token]) == original
    else:
        assert user.email == new_email
        assert user.check_password('New-Password-123!')
        assert cache.get(old_key) is None
        assert cache.get(new_key)['email'] == new_email
        assert set(resolve_account_fields_by_token_ids([old_token, new_token])) == {new_token}


def test_account_hash_refresh_uses_saved_values(user, django_capture_on_commit_callbacks):
    email = 'committed@example.com'
    with django_capture_on_commit_callbacks(execute=True):
        user.email = email
        user.wikimedia_username = 'CommittedWiki'
        user.save(update_fields=['email', 'wikimedia_username'])
        user.email = 'unsaved@example.com'
        user.wikimedia_username = 'UnsavedWiki'

    assert cache.get(_account_hash_cache_key(encode_email(email))) == {
        'email': email,
        'wikimedia_username': 'CommittedWiki',
    }
    assert cache.get(_account_hash_cache_key(encode_email(user.email))) is None


@pytest.mark.parametrize(
    ('field', 'first', 'latest'),
    [('email', 'first@example.com', 'latest@example.com'), ('wikimedia_username', 'FirstWiki', 'LatestWiki')],
)
def test_delayed_refresh_publishes_current_identity(user, django_capture_on_commit_callbacks, field, first, latest):
    original_token = encode_email(user.email)
    with django_capture_on_commit_callbacks(execute=True):
        resolve_account_fields_by_token_ids([original_token])
    with django_capture_on_commit_callbacks(execute=False) as delayed:
        setattr(user, field, first)
        user.save(update_fields=[field])

    # Cache a lookup between writes, then let the second transaction's callbacks run first.
    intermediate_token = encode_email(user.email)
    with django_capture_on_commit_callbacks(execute=True):
        resolve_account_fields_by_token_ids([intermediate_token])
    with django_capture_on_commit_callbacks(execute=True):
        setattr(user, field, latest)
        user.save(update_fields=[field])
    for callback in delayed:
        callback()

    current_token = encode_email(user.email)
    assert cache.get(_account_hash_cache_key(current_token))[field] == latest
    for stale_token in {original_token, intermediate_token} - {current_token}:
        assert cache.get(_account_hash_cache_key(stale_token)) is None


def test_refresh_skips_missing_account(mocker):
    publish = mocker.patch('eventyay.base.services.user.refresh_account_hash_cache')
    refresh_account_hash_cache_for_user(-1, using='default')
    publish.assert_not_called()


def test_username_only_save_uses_stored_account_fields(user, event, django_capture_on_commit_callbacks):
    email = user.email
    user.email = None
    user.event = event
    user.wikimedia_username = 'UpdatedWiki'
    with django_capture_on_commit_callbacks(execute=True):
        user.save(update_fields=['wikimedia_username'])

    assert cache.get(_account_hash_cache_key(encode_email(email))) == {
        'email': email,
        'wikimedia_username': 'UpdatedWiki',
    }


def test_account_cache_tracks_changes_to_event_membership(user, event, django_capture_on_commit_callbacks):
    token = encode_email(user.email)
    key = _account_hash_cache_key(token)
    with django_capture_on_commit_callbacks(execute=True):
        resolve_account_fields_by_token_ids([token])
    assert cache.get(key)['email'] == user.email

    with scope(event=event), django_capture_on_commit_callbacks(execute=True):
        user.event = event
        user.save(update_fields=['event'])
    assert cache.get(key) is None

    with scope(event=event), django_capture_on_commit_callbacks(execute=True):
        user.event = None
        user.save(update_fields=['event_id'])
    assert cache.get(key)['email'] == user.email


@pytest.mark.parametrize(
    ('field', 'updated'),
    [('email', 'renamed@example.com'), ('wikimedia_username', 'UpdatedWiki')],
)
def test_delayed_lookup_does_not_republish_stale_identity(user, django_capture_on_commit_callbacks, field, updated):
    old_token = encode_email(user.email)
    new_token = encode_email(updated) if field == 'email' else old_token
    with django_capture_on_commit_callbacks(execute=False) as delayed:
        result = resolve_account_fields_by_token_ids([old_token, new_token])
    assert result[old_token]['email'] == user.email
    assert cache.get(_account_hash_cache_key(old_token)) is None

    with django_capture_on_commit_callbacks(execute=True):
        setattr(user, field, updated)
        user.save(update_fields=[field])
    for callback in delayed:
        callback()

    if old_token != new_token:
        assert cache.get(_account_hash_cache_key(old_token)) is None
    assert cache.get(_account_hash_cache_key(new_token))[field] == updated


@pytest.mark.parametrize('renamed_email', ['moved@example.com', None])
def test_delayed_rename_callbacks_preserve_reclaimed_email(user, django_capture_on_commit_callbacks, renamed_email):
    reclaimed_email = user.email
    reclaimed_token = encode_email(reclaimed_email)
    reclaimed_key = _account_hash_cache_key(reclaimed_token)

    with django_capture_on_commit_callbacks(execute=False) as rename_callbacks:
        user.email = renamed_email
        user.save(update_fields=['email'])
    with django_capture_on_commit_callbacks(execute=False) as reader_callbacks:
        assert resolve_account_fields_by_token_ids([reclaimed_token]) == {}
    with django_capture_on_commit_callbacks(execute=True):
        claimant = User.objects.create_user(email=reclaimed_email, wikimedia_username='ClaimantWiki')

    expected = {'email': claimant.email, 'wikimedia_username': 'ClaimantWiki'}
    assert cache.get(reclaimed_key) == expected
    with CaptureQueriesContext(connection) as reconciliation:
        for callback in rename_callbacks:
            callback()
    for callback in reader_callbacks:
        callback()

    assert len([query for query in reconciliation if 'FOR UPDATE' in query['sql']]) == 1
    assert cache.get(reclaimed_key) == expected
    if renamed_email:
        assert cache.get(_account_hash_cache_key(encode_email(renamed_email))) == {
            'email': renamed_email,
            'wikimedia_username': (user.wikimedia_username or '').strip(),
        }


def test_lookup_rollback_discards_uncommitted_hit_and_miss(user, django_capture_on_commit_callbacks):
    old_token = encode_email(user.email)
    new_token = encode_email('rolled-back@example.com')
    with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
        user.email = 'rolled-back@example.com'
        user.save(update_fields=['email'])
        assert set(resolve_account_fields_by_token_ids([old_token, new_token])) == {new_token}
        transaction.set_rollback(True)

    assert cache.get(_account_hash_cache_key(old_token)) is None
    assert cache.get(_account_hash_cache_key(new_token)) is None


def test_account_lookup_batches_matches_and_caches_misses(
    user, django_capture_on_commit_callbacks, django_assert_num_queries
):
    other = User.objects.create_user(email='other@example.com')
    tokens = [encode_email(email) for email in (user.email, other.email, 'absent@example.com')]
    with CaptureQueriesContext(connection) as scan, django_capture_on_commit_callbacks(execute=False) as delayed:
        result = resolve_account_fields_by_token_ids(tokens)

    assert set(result) == set(tokens[:2])
    assert all('FOR UPDATE' not in query['sql'] for query in scan)
    with CaptureQueriesContext(connection) as fill:
        for callback in delayed:
            callback()
    locks = [query['sql'] for query in fill if 'FOR UPDATE' in query['sql']]
    assert len(locks) == 1
    assert 'SKIP LOCKED' in locks[0]
    with django_assert_num_queries(0):
        assert resolve_account_fields_by_token_ids(tokens) == result


@pytest.mark.parametrize('method', ['set_many', 'add'])
def test_lookup_cache_failure_does_not_abort_commit(user, mocker, caplog, django_capture_on_commit_callbacks, method):
    mocker.patch.object(caches['default'], method, side_effect=RedisError('redis unavailable'))
    tokens = [encode_email(user.email), encode_email('absent@example.com')]
    with django_capture_on_commit_callbacks(execute=True):
        assert set(resolve_account_fields_by_token_ids(tokens)) == {tokens[0]}
    assert 'Failed to cache account lookup results' in caplog.text


@pytest.mark.django_db(transaction=True, available_apps=[app.name for app in apps.get_app_configs()])
@pytest.mark.parametrize(
    ('step', 'error'),
    [
        ('version', RedisError),
        ('invalidate', RedisError),
        ('refresh', OSError),
        ('read', DatabaseError),
        ('username', DatabaseError),
    ],
)
def test_identity_cache_failure_does_not_stop_commit_callbacks(mocker, caplog, step, error):
    user = User.objects.create_user(email='old-login@example.com')
    old_key = _account_hash_cache_key(encode_email(user.email))
    new_key = _account_hash_cache_key(encode_email('new-login@example.com'))
    assert cache.get(old_key)['email'] == user.email
    cache.set(new_key, _EMAIL_HASH_CACHE_MISS)
    later_emails = []
    backend = caches['default']

    def fail_version_sync(self):
        raise error('version sync unavailable')

    if step == 'version':
        mocker.patch.object(User, '_set_cache_version_sync', new=fail_version_sync)
    with transaction.atomic():
        if step == 'username':
            user.wikimedia_username = 'NewWiki'
            user.save(update_fields=['wikimedia_username'])
        else:
            user.email = 'new-login@example.com'
            user.save(update_fields=['email'])
        # Only fail the post-commit operation, after the save's own locking read.
        if step == 'invalidate':
            mocker.patch.object(
                backend,
                'delete_many',
                wraps=backend.delete_many,
                side_effect=[error('delete failed'), DEFAULT],
            )
        elif step == 'refresh':
            mocker.patch.object(backend, 'set', side_effect=error('write failed'))
        elif step in ('read', 'username'):
            mocker.patch.object(UserQuerySet, 'select_for_update', side_effect=error('read failed'))
        transaction.on_commit(lambda: later_emails.append(User.objects.get(pk=user.pk).email))

    assert later_emails == [user.email]
    assert any(record.exc_info and isinstance(record.exc_info[1], error) for record in caplog.records)
    assert cache.get(old_key) is None
    if step in ('version', 'invalidate'):
        assert cache.get(new_key)['email'] == user.email
    elif step == 'refresh':
        assert cache.get(new_key) is None


def test_reclaimed_refresh_continues_after_one_write_failure(user, mocker, caplog, django_capture_on_commit_callbacks):
    reclaimed_email = user.email
    reclaimed_key = _account_hash_cache_key(encode_email(reclaimed_email))
    with django_capture_on_commit_callbacks(execute=False) as delayed:
        user.email = 'moved@example.com'
        user.save(update_fields=['email'])
    claimant = User.objects.create_user(email=reclaimed_email, wikimedia_username='ClaimantWiki')
    backend = caches['default']
    mocker.patch.object(backend, 'set', wraps=backend.set, side_effect=[OSError('write failed'), DEFAULT])

    for callback in delayed:
        callback()

    assert cache.get(_account_hash_cache_key(encode_email(user.email))) is None
    assert cache.get(reclaimed_key) == {'email': claimant.email, 'wikimedia_username': 'ClaimantWiki'}
    assert 'Failed to refresh account hash cache' in caplog.text
