import hashlib
import logging
import secrets
import time

from django.conf import settings
from django.core.cache import cache
from django.http import HttpRequest

from eventyay.common.consts import KEY_LAST_FORCE_LOGIN, KEY_LAST_LOGIN_CHECK, KEY_LONG_SESSION, KEY_PINNED_USER_AGENT


class SessionInvalid(Exception):  # NOQA: N818
    pass


class SessionReauthRequired(Exception):  # NOQA: N818
    pass


# Matches Celery's default result expiry.
CHECKOUT_TASK_OWNER_TIMEOUT = 24 * 60 * 60
# In-flight requests may still send the pre-login cookie after session rotation.
CHECKOUT_TASK_OWNER_ROTATION_GRACE = 120
CHECKOUT_TASK_OWNER_SESSION_KEY = '_checkout_task_owner'
_CHECKOUT_TASK_OWNER_CACHE_PREFIX = 'checkout_task_owner:'
_CHECKOUT_TASK_OWNER_REVOKED_PREFIX = 'checkout_task_owner_revoked:'


def _checkout_task_owner_cache_key(session_key: str) -> str:
    return f'{_CHECKOUT_TASK_OWNER_CACHE_PREFIX}{session_key}'


def _checkout_task_owner_revoked_key(session_key: str) -> str:
    return f'{_CHECKOUT_TASK_OWNER_REVOKED_PREFIX}{session_key}'


def _session_keys_for_owner(request: HttpRequest) -> set[str]:
    keys: set[str] = set()
    if hasattr(request, 'session') and request.session.session_key:
        keys.add(request.session.session_key)
    cookie_session_key = request.COOKIES.get(settings.SESSION_COOKIE_NAME)
    if cookie_session_key:
        keys.add(cookie_session_key)
    return keys


def revoke_checkout_task_owner(request: HttpRequest) -> None:
    """Drop cookie-recovery mappings so a stolen pre-logout cookie cannot reattach the owner."""
    for session_key in _session_keys_for_owner(request):
        cache.delete(_checkout_task_owner_cache_key(session_key))
        cache.set(_checkout_task_owner_revoked_key(session_key), True, CHECKOUT_TASK_OWNER_TIMEOUT)


def limit_checkout_task_owner_cookie_recovery(
    request: HttpRequest, timeout: int = CHECKOUT_TASK_OWNER_ROTATION_GRACE
) -> None:
    """Keep pre-login cookie recovery only long enough for in-flight requests after rotation."""
    if not hasattr(request, 'session'):
        return
    cookie_session_key = request.COOKIES.get(settings.SESSION_COOKIE_NAME)
    session_key = request.session.session_key
    if not cookie_session_key or not session_key or cookie_session_key == session_key:
        return
    cache_key = _checkout_task_owner_cache_key(cookie_session_key)
    owner = cache.get(cache_key)
    if owner:
        cache.set(cache_key, owner, timeout)


def checkout_task_owner(request: HttpRequest) -> str:
    """
    Stable principal for async checkout/task authorization across session key rotation.

    Prefer the value stored in the session so login rotation keeps the same owner, and use
    the cache to allocate it concurrently safe when two requests race before an owner exists.
    """
    if not hasattr(request, 'session'):
        return ''

    # Loading the session may clear session_key for unknown or expired cookies.
    owner = request.session.get(CHECKOUT_TASK_OWNER_SESSION_KEY)

    session_key = request.session.session_key
    if owner:
        if not session_key:
            request.session.create()
            session_key = request.session.session_key
        if session_key:
            cache.set(_checkout_task_owner_cache_key(session_key), owner, CHECKOUT_TASK_OWNER_TIMEOUT)
            return owner

    if session_key:
        owner = cache.get(_checkout_task_owner_cache_key(session_key))
        if owner:
            request.session[CHECKOUT_TASK_OWNER_SESSION_KEY] = owner
            request.session.modified = True
            return owner

    # After rotation the cookie can still reference the old key while the cache mirrors the owner.
    # Recover that owner for this request only so a stolen pre-login cookie cannot mint a new
    # long-lived session during the grace window.
    cookie_session_key = request.COOKIES.get(settings.SESSION_COOKIE_NAME)
    if (
        cookie_session_key
        and cookie_session_key != session_key
        and cache.get(_checkout_task_owner_revoked_key(cookie_session_key)) is not True
    ):
        owner = cache.get(_checkout_task_owner_cache_key(cookie_session_key))
        if owner:
            return owner

    if not session_key:
        request.session.create()
        session_key = request.session.session_key
    if not session_key:
        return ''

    owner = secrets.token_hex(16)
    cache_key = _checkout_task_owner_cache_key(session_key)
    if not cache.add(cache_key, owner, CHECKOUT_TASK_OWNER_TIMEOUT):
        owner = cache.get(cache_key) or owner
    request.session[CHECKOUT_TASK_OWNER_SESSION_KEY] = owner
    request.session.modified = True
    return owner


def get_user_agent_hash(request: HttpRequest) -> str:
    return hashlib.sha256(request.headers['User-Agent'].encode()).hexdigest()


# Raises:
# - SessionInvalid: when the session is invalid and should be cleared.
# - SessionReauthRequired: when the session is still valid but the user should be re-authenticated.
def assert_session_valid(request: HttpRequest) -> bool:
    now = time.time()

    if not (settings.EVENTYAY_LONG_SESSIONS and request.session.get(KEY_LONG_SESSION, False)):
        last_login_check = request.session.get(KEY_LAST_LOGIN_CHECK, now)
        if (
            now - request.session.get(KEY_LAST_FORCE_LOGIN, now)
            > settings.EVENTYAY_SESSION_TIMEOUT_ABSOLUTE
        ):
            request.session[KEY_LAST_FORCE_LOGIN] = 0
            raise SessionInvalid()
        if now - last_login_check > settings.EVENTYAY_SESSION_TIMEOUT_RELATIVE:
            raise SessionReauthRequired()

    if 'User-Agent' in request.headers:
        if KEY_PINNED_USER_AGENT in request.session:
            if request.session.get(KEY_PINNED_USER_AGENT) != get_user_agent_hash(request):
                if settings.EVENTYAY_LONG_SESSIONS and request.session.get(KEY_LONG_SESSION, False):
                    # Long session: re-pin UA instead of invalidating (UA can change with device/viewport).
                    request.session[KEY_PINNED_USER_AGENT] = get_user_agent_hash(request)
                else:
                    raise SessionInvalid()
        else:
            request.session[KEY_PINNED_USER_AGENT] = get_user_agent_hash(request)

    request.session[KEY_LAST_LOGIN_CHECK] = int(time.time())
    return True


class OneLineWarningFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.exc_info = None
        record.exc_text = None
        record.levelno = logging.WARNING
        record.levelname = 'WARNING'
        return True