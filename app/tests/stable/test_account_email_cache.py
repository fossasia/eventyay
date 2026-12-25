import pytest
from django.core.cache import cache
from django.test import override_settings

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
def disable_video_version_updates(mocker):
    # The independent Channels callback needs a running event loop.
    mocker.patch('eventyay.base.models.cache.VersionedModel._set_cache_version_sync')


@pytest.mark.parametrize('queue_fails', [True, False])
@override_settings(CACHES=LOCMEM_CACHE)
def test_login_change_publishes_identity_only_on_commit(user, mocker, django_capture_on_commit_callbacks, queue_fails):
    cache.clear()
    old_email = user.email
    old_password = user.password
    new_email = 'new-login@example.com'
    old_token, new_token = encode_email(old_email), encode_email(new_email)
    old_key, new_key = _account_hash_cache_key(old_token), _account_hash_cache_key(new_token)
    # Prime a hit for the current address and a miss for the attempted address.
    original = resolve_account_fields_by_token_ids([old_token, new_token])
    assert set(original) == {old_token}
    enqueue = mocker.patch('eventyay.common.mail.mail_send_task.apply_async')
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


@override_settings(CACHES=LOCMEM_CACHE)
def test_account_hash_refresh_uses_saved_values(user, django_capture_on_commit_callbacks):
    cache.clear()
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
@override_settings(CACHES=LOCMEM_CACHE)
def test_delayed_refresh_publishes_current_identity(user, django_capture_on_commit_callbacks, field, first, latest):
    cache.clear()
    original_token = encode_email(user.email)
    resolve_account_fields_by_token_ids([original_token])
    with django_capture_on_commit_callbacks(execute=False) as delayed:
        setattr(user, field, first)
        user.save(update_fields=[field])

    # Cache a lookup between writes, then let the second transaction's callbacks run first.
    intermediate_token = encode_email(user.email)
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
