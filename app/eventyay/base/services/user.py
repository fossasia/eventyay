import logging
import operator
from collections import namedtuple
from datetime import timedelta
from functools import reduce
from typing import Any, TypedDict

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.exceptions import ChannelFull
from channels.layers import get_channel_layer
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.core.paginator import InvalidPage, Paginator
from django.db.models import Case, CharField, Exists, F, Func, OuterRef, Q, TextField, Value, When
from django.db.models.fields.json import KeyTextTransform, KeyTransform
from django.db.models.functions import Cast, Coalesce, Lower, NullIf, Trim, Upper
from django.db.models.lookups import Exact
from django.db.transaction import atomic, on_commit
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled
from redis.exceptions import RedisError

from eventyay.base.models import AuditLog
from eventyay.base.models.auth import PRIVATE_PROFILE_KEYS, User, public_profile
from eventyay.base.models.chat import ChatEvent, Membership
from eventyay.base.models.event import EventView
from eventyay.base.models.orders import Order, OrderPosition
from eventyay.base.models.room import AnonymousInvite, RoomView
from eventyay.base.operational_logging import OUTCOME_FAILURE, is_safe_identifier, log_event
from eventyay.base.public_profile import (
    VISIBILITY_ANONYMOUS,
    VISIBILITY_PRIVATE,
    VISIBILITY_PUBLIC,
    delete_public_avatars,
    profile_avatar_url,
    public_avatar_path_for_url,
    public_identity_fields,
    resolve_visibility,
    show_publicly_for_visibility,
    stored_visibility,
    visibility_for_show_flag,
    visible_display_name,
)
from eventyay.core.permissions import Permission
from eventyay.eventyay_common.utils import encode_email
from eventyay.features.live.channels import GROUP_EVENT, GROUP_ROOM_VIEWERS, GROUP_USER
from eventyay.features.live.exceptions import ConsumerException


logger = logging.getLogger(__name__)

_WIKI_PROFILE_FIELD_KEYS = (
    "wikimedia_username",
    "wikimania_username",
    "wiki_username",
)

# Non-empty sentinel: Redis cache may not round-trip empty strings reliably.
_EMAIL_HASH_CACHE_MISS = "-"
_EMAIL_HASH_CACHE_TTL = 1800
# Negative account lookups use a shorter TTL and cache.add so a concurrent
# account create can overwrite (or block) a stale miss.
_ACCOUNT_HASH_MISS_TTL = 60


def display_wikimedia_username_from_profile(profile, stored_username):
    if stored_username:
        return stored_username
    fields = (profile or {}).get("fields")
    if not isinstance(fields, dict):
        return ""
    for key in _WIKI_PROFILE_FIELD_KEYS:
        val = fields.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _is_email_hash_uid_token(token_id):
    if not token_id or len(token_id) != 7:
        return False
    return all(c in "0123456789ABCDEFabcdef" for c in token_id)


def _ticket_lookup(mapping, token_id):
    """Return a ticket/account row dict keyed by token_id (case-insensitive)."""
    if not token_id or not mapping:
        return {}
    if token_id in mapping:
        return mapping[token_id]
    token_upper = token_id.upper()
    for key, value in mapping.items():
        if key.upper() == token_upper:
            return value
    return {}


def _order_email_hash_keys(email):
    """Return upper-case hash keys for an order email (raw and lowercased)."""
    normalized = (email or "").strip()
    if not normalized:
        return ()
    keys = {encode_email(normalized).upper()}
    lowered = normalized.lower()
    if lowered != normalized:
        keys.add(encode_email(lowered).upper())
    return tuple(keys)


def _account_email_token_ids(email):
    """Email-hash tokens for this account address, including its lowercase form.

    An order contact email is not an account. Ticket links hash the purchaser
    address as stored, and that must not attach those personas to the account.
    """
    return {key.upper() for key in _order_email_hash_keys(email)}


def _persona_contact_conflicts(video_user, account_email):
    """True when this persona already names a different account."""
    contact = video_contact_email_from_profile(
        video_user.profile if isinstance(video_user.profile, dict) else {}
    )
    account = (account_email or "").strip().lower()
    return bool(contact and account and contact.lower() != account)


def _make_ticket_row(order_code, ticket_code, contact_email):
    return {
        "order_code": order_code,
        "ticket_code": ticket_code,
        "contact_email": (contact_email or "").strip(),
    }


def _email_hash_cache_key(event_id, token_hash):
    return f'video:email_hash:{event_id}:{token_hash}'


def _account_hash_cache_key(token_hash):
    return f'video:account_hash:{token_hash}'


def _set_hash_cache_values(keys, value, ttl=_EMAIL_HASH_CACHE_TTL):
    for key in keys:
        cache.set(key, value, ttl)


def _add_hash_cache_misses(keys, ttl=_ACCOUNT_HASH_MISS_TTL):
    """Store misses only if the key is empty so a concurrent hit wins."""
    for key in keys:
        cache.add(key, _EMAIL_HASH_CACHE_MISS, ttl)


def _cache_email_hash_hits(event_id, email):
    _set_hash_cache_values(
        (_email_hash_cache_key(event_id, h) for h in _order_email_hash_keys(email)),
        email,
    )


def _cache_account_hash_hits(email, wikimedia_username=''):
    """Cache platform account fields for all email-hash variants of an address."""
    payload = {
        'email': email,
        'wikimedia_username': (wikimedia_username or '').strip(),
    }
    _set_hash_cache_values(
        (_account_hash_cache_key(h) for h in _order_email_hash_keys(email)),
        payload,
    )


def invalidate_account_hash_cache_for_emails(emails):
    """
    Drop account-hash cache entries for the given emails.

    Call when a platform account is created or its email / Wikimedia username
    changes so auth does not keep a stale hit or a cached miss.
    Team permission edits do not need this: traits are recomputed live.
    """
    keys = []
    for email in emails:
        for h in _order_email_hash_keys(email):
            keys.append(_account_hash_cache_key(h))
    if keys:
        cache.delete_many(keys)


def refresh_account_hash_cache(email, wikimedia_username=''):
    """Invalidate then write-through current account fields for an email."""
    normalized = (email or '').strip()
    if not normalized:
        return
    invalidate_account_hash_cache_for_emails([normalized])
    _cache_account_hash_hits(normalized, wikimedia_username)


def _unresolved_hash_tokens(token_ids, ticket_by_token):
    return [
        t
        for t in token_ids
        if t and _is_email_hash_uid_token(t) and not _ticket_lookup(ticket_by_token, t)
    ]


def video_contact_email_from_profile(profile):
    # Profiles can come from a signed token, so the value may not be text.
    contact_email = (profile or {}).get("contact_email")
    return contact_email.strip() if isinstance(contact_email, str) else ""


def video_display_name_from_profile(profile):
    return ((profile or {}).get("display_name") or "").strip()


def admin_users_list_q():
    """Platform accounts plus ticket-only video personas (no duplicate platform email)."""
    contact_email_ref = KeyTextTransform("contact_email", OuterRef("profile"))
    platform_email_match = (
        User.objects.filter(event__isnull=True)
        .exclude(email="")
        .annotate(lower_email=Lower("email"))
        .filter(lower_email=Lower(contact_email_ref))
    )
    return Q(event__isnull=True) | (
        Q(event__isnull=False)
        & ~Q(profile__contact_email="")
        & ~Exists(platform_email_match)
    )


def resolve_video_display_names_by_contact_emails(emails):
    """Map platform contact email to the latest video display name from event personas."""
    uniq = list(dict.fromkeys((e or "").strip().lower() for e in emails if e))
    if not uniq:
        return {}
    email_conditions = reduce(
        operator.or_, (Q(profile__contact_email__iexact=e) for e in uniq), Q()
    )
    result = {}
    with scopes_disabled():
        for row in (
            User.objects.filter(event__isnull=False)
            .filter(email_conditions)
            .order_by("-last_login", "-id")
            .values("profile")
        ):
            profile = row.get("profile") or {}
            email = video_contact_email_from_profile(profile).lower()
            if not email or email in result:
                continue
            display_name = video_display_name_from_profile(profile)
            if display_name:
                result[email] = display_name
    return result


def platform_user_video_display_name(platform_user, video_names_by_email):
    """Display name for admin user list: video persona, then Wikimedia, then nick."""
    email = (platform_user.email or "").strip().lower()
    if email:
        video_name = (video_names_by_email.get(email) or "").strip()
        if video_name:
            return video_name
    wikimedia = (platform_user.wikimedia_username or "").strip()
    if wikimedia:
        return wikimedia
    return (platform_user.nick or "").strip()


def admin_public_fields_from_user_row(user_row, ticket_by_token, account_by_token=None):
    """Admin-only list fields derived from a User values() row and ticket lookup."""
    tid = user_row["token_id"]
    ticket = _ticket_lookup(ticket_by_token, tid)
    account = _ticket_lookup(account_by_token, tid)
    profile = user_row.get("profile") or {}
    return {
        "moderation_state": user_row["moderation_state"],
        "token_id": tid,
        "email": video_contact_email_from_profile(profile)
        or (user_row.get("email") or "").strip()
        or ticket.get("contact_email", "")
        or account.get("email", ""),
        "wikimedia_username": display_wikimedia_username_from_profile(
            profile,
            user_row.get("wikimedia_username") or account.get("wikimedia_username"),
        ),
        "order_code": ticket.get("order_code"),
        "ticket_code": ticket.get("ticket_code"),
    }


def resolve_account_names_by_email(emails):
    """Return a lowercase email -> account full name map for platform users."""
    uniq = list(dict.fromkeys((e or "").strip().lower() for e in emails if e))
    if not uniq:
        return {}
    email_conditions = reduce(
        operator.or_, (Q(email__iexact=e) for e in uniq), Q()
    )
    with scopes_disabled():
        rows = list(
            User.objects.filter(event__isnull=True)
            .filter(email_conditions)
            .values("email", "fullname")
        )
    result = {}
    for row in rows:
        email = (row.get("email") or "").strip().lower()
        if email and email not in result:
            result[email] = (row.get("fullname") or "").strip()
    return result


def resolve_wikimedia_usernames_by_email(emails):
    """Return a lowercase email -> Wikimedia username map from account users."""
    uniq = list(dict.fromkeys((e or "").strip().lower() for e in emails if e))
    if not uniq:
        return {}
    email_conditions = reduce(
        operator.or_, (Q(email__iexact=e) for e in uniq), Q()
    )
    with scopes_disabled():
        rows = list(
            User.objects.filter(event__isnull=True)
            .filter(email_conditions)
            .exclude(wikimedia_username__isnull=True)
            .exclude(wikimedia_username__exact="")
            .values("email", "wikimedia_username")
        )
    result = {}
    for row in rows:
        email = (row.get("email") or "").strip().lower()
        if email and email not in result:
            result[email] = (row.get("wikimedia_username") or "").strip()
    return result


def resolve_account_fields_by_token_ids(token_ids):
    """Map video JWT uid (email hash) to account email and Wikimedia username.

    Uses a short-TTL cache keyed by email hash so hot paths (Video auth /
    websocket connect) avoid a full platform-user table scan on every call.
    Entries are invalidated when a platform account email/username changes.
    """
    hash_tokens = [t for t in token_ids if t and _is_email_hash_uid_token(t)]
    if not hash_tokens:
        return {}
    wanted = {t.upper() for t in hash_tokens}
    result = {}
    uncached = set()
    for h in wanted:
        val = cache.get(_account_hash_cache_key(h))
        if val is None:
            uncached.add(h)
        elif val and val != _EMAIL_HASH_CACHE_MISS:
            result[h] = val

    if uncached:
        with scopes_disabled():
            for row in (
                User.objects.filter(event__isnull=True)
                .exclude(email__isnull=True)
                .exclude(email__exact="")
                .values("email", "wikimedia_username")
                .iterator(chunk_size=2000)
            ):
                email = (row.get("email") or "").strip()
                if not email:
                    continue
                email_hashes = _order_email_hash_keys(email)
                matched_hashes = [
                    h for h in email_hashes if h in uncached and h not in result
                ]
                if not matched_hashes:
                    continue
                payload = {
                    "email": email,
                    "wikimedia_username": (
                        row.get("wikimedia_username") or ""
                    ).strip(),
                }
                for h in matched_hashes:
                    result[h] = payload
                _cache_account_hash_hits(email, payload["wikimedia_username"])
                uncached.difference_update(email_hashes)
                if not uncached:
                    break
        # Use add() so a concurrent account create/write-through wins over this miss.
        _add_hash_cache_misses(
            _account_hash_cache_key(h) for h in uncached
        )

    return {
        token: result[token.upper()]
        for token in hash_tokens
        if token.upper() in result
    }


def resolve_video_jwt_contact_email(event_id, token_id):
    """
    Resolve the contact email for an event-scoped user created from a video JWT uid.

    Order ticket links use ``encode_email(order.email)`` or a position pseudonym;
    logged-in organisers and talk users use ``encode_email(platform_user.email)``.
    """
    normalized_token = (token_id or "").strip()
    if not normalized_token:
        return None

    ticket_rows = build_admin_ticket_rows_by_token(event_id, [normalized_token])
    ticket = _ticket_lookup(ticket_rows, normalized_token)
    email = (ticket.get("contact_email") or "").strip()
    if email:
        return email.lower()

    if _is_email_hash_uid_token(normalized_token):
        accounts = resolve_account_fields_by_token_ids([normalized_token])
        for key, account in accounts.items():
            if key.upper() == normalized_token.upper():
                email = (account.get("email") or "").strip()
                if email:
                    return email.lower()
    return None


def apply_video_jwt_contact_to_profile(user, event_id, token_id):
    """Store resolved contact email on an event-scoped user's profile (not User.email)."""
    contact_email = resolve_video_jwt_contact_email(event_id, token_id)
    if not contact_email:
        return
    profile = dict(user.profile or {})
    stored = (profile.get("contact_email") or "").strip()
    if stored.lower() == contact_email.lower():
        return
    # A hash can collide. An explicit other contact email stays on this persona.
    if stored:
        return
    profile["contact_email"] = contact_email
    user.profile = profile
    user.save(update_fields=["profile"])


def latest_paid_ticket_rows_by_email(event_id, emails):
    """Map each lowercased order email to its latest paid ticket row on this event."""
    if not emails:
        return {}
    wanted = {e.strip().lower() for e in emails if e and e.strip()}
    if not wanted:
        return {}
    result = {}
    with scopes_disabled():
        rows = (
            OrderPosition.objects.annotate(buyer_email=Lower("order__email"))
            .filter(
                buyer_email__in=wanted,
                order__event_id=event_id,
                order__status=Order.STATUS_PAID,
                addon_to__isnull=True,
                canceled=False,
            )
            .select_related("order")
            .order_by("-order__datetime", "positionid")
        )
        for pos in rows:
            key = (pos.order.email or "").strip().lower()
            if key and key not in result:
                result[key] = _make_ticket_row(
                    pos.order.code, pos.secret, pos.order.email
                )
    return result


def build_admin_ticket_rows_by_token(event_id, token_ids):
    """
    Map a video user's JWT ``uid`` (stored as ``User.token_id``) to Pretix order data.

    Tokens are either ``OrderPosition.pseudonymization_id`` or ``encode_email(order.email)``
    (seven hex characters) as used by presale video join links.
    """
    uniq = list(dict.fromkeys(t for t in token_ids if t))
    if not uniq:
        return {}
    result = {}
    pseudonym_q = reduce(
        operator.or_, (Q(pseudonymization_id__iexact=t) for t in uniq), Q()
    )
    with scopes_disabled():
        for row in OrderPosition.objects.filter(
            pseudonym_q,
            order__event_id=event_id,
            addon_to__isnull=True,
            canceled=False,
            order__status=Order.STATUS_PAID,
        ).values(
            "pseudonymization_id",
            "secret",
            "order__code",
            "order__email",
        ):
            pid = row["pseudonymization_id"]
            for t in uniq:
                if pid and t and pid.upper() == t.upper() and not _ticket_lookup(result, t):
                    result[t] = _make_ticket_row(
                        row["order__code"], row["secret"], row["order__email"]
                    )
                    break
    need_hash = [
        t
        for t in uniq
        if not _ticket_lookup(result, t) and _is_email_hash_uid_token(t)
    ]
    if need_hash:
        need_hash_upper = {t.upper() for t in need_hash}
        hash_to_email = {}

        # Satisfy as many tokens as possible from the per-token cache.
        # Each entry is small (one email string) and stable — a token_id derived
        # from encode_email(email) never changes for a given address.
        uncached = set()
        for h in need_hash_upper:
            val = cache.get(_email_hash_cache_key(event_id, h))
            if val is not None:
                if val and val != _EMAIL_HASH_CACHE_MISS:
                    hash_to_email[h] = val
                # Sentinel marks a cached negative lookup (no matching email).
            else:
                uncached.add(h)

        # Stream DB only for tokens that were not in cache.
        if uncached:
            with scopes_disabled():
                for email in (
                    Order.objects.filter(event_id=event_id)
                    .filter(status=Order.STATUS_PAID)
                    .exclude(email__isnull=True)
                    .exclude(email__exact="")
                    .values_list('email', flat=True)
                    .iterator(chunk_size=2000)
                ):
                    matched_hash = None
                    for h in _order_email_hash_keys(email):
                        if h in uncached and h not in hash_to_email:
                            matched_hash = h
                            break
                    if matched_hash:
                        hash_to_email[matched_hash] = email
                        _cache_email_hash_hits(event_id, email)
                        uncached.discard(matched_hash)
                        if not uncached:
                            break
        _set_hash_cache_values(
            (
                _email_hash_cache_key(event_id, h)
                for h in need_hash_upper
                if h not in hash_to_email
            ),
            _EMAIL_HASH_CACHE_MISS,
        )

        resolved = [
            hash_to_email[t.upper()]
            for t in need_hash
            if t.upper() in hash_to_email
        ]
        positions_by_email = latest_paid_ticket_rows_by_email(
            event_id, list(dict.fromkeys(resolved))
        )
        for t in need_hash:
            email = hash_to_email.get(t.upper())
            if not email:
                continue
            row = positions_by_email.get(email.strip().lower())
            if row:
                result[t] = dict(row)
    return result


def build_admin_ticket_lookups(event_id, token_ids):
    """Return ticket and account lookup maps for admin user list fields."""
    uniq = list(dict.fromkeys(t for t in token_ids if t))
    ticket_by_token = build_admin_ticket_rows_by_token(event_id, uniq)
    unresolved = _unresolved_hash_tokens(uniq, ticket_by_token)
    account_by_token = (
        resolve_account_fields_by_token_ids(unresolved) if unresolved else {}
    )
    email_by_token = {
        token: (_ticket_lookup(account_by_token, token).get("email") or "").strip()
        for token in unresolved
    }
    rows_by_email = latest_paid_ticket_rows_by_email(
        event_id, list(dict.fromkeys(e for e in email_by_token.values() if e))
    )
    for token, email in email_by_token.items():
        row = rows_by_email.get(email.lower())
        if row:
            ticket_by_token[token] = dict(row)
            _cache_email_hash_hits(event_id, email)
    return ticket_by_token, account_by_token


def _resolve_admin_fields_for_users(event_id, users_data):
    """Build admin-only list fields for event-scoped user rows."""
    if not users_data:
        return {}
    token_ids = [u["token_id"] for u in users_data if u.get("token_id")]
    ticket_by_token, account_by_token = build_admin_ticket_lookups(event_id, token_ids)
    admin_fields_by_id = {}
    emails_to_resolve = []
    for u in users_data:
        fields = admin_public_fields_from_user_row(
            u, ticket_by_token, account_by_token
        )
        admin_fields_by_id[u["id"]] = fields
        if fields.get("email") and not fields.get("wikimedia_username"):
            emails_to_resolve.append(fields["email"])
    if emails_to_resolve:
        email_to_wikimedia = resolve_wikimedia_usernames_by_email(emails_to_resolve)
        for fields in admin_fields_by_id.values():
            if not fields.get("wikimedia_username"):
                email = (fields.get("email") or "").strip().lower()
                if email and email in email_to_wikimedia:
                    fields["wikimedia_username"] = email_to_wikimedia[email]
    account_tokens = []
    for user_row in users_data:
        token = _video_token_base(user_row.get("token_id"))
        if _is_email_hash_uid_token(token):
            account_tokens.append(token)
    account_by_token = (
        resolve_account_fields_by_token_ids(account_tokens) if account_tokens else {}
    )
    verified_email_by_id = {
        user_row["id"]: _account_email_for_admin_row(user_row, account_by_token)
        for user_row in users_data
    }
    account_names = resolve_account_names_by_email(verified_email_by_id.values())
    for user_id, fields in admin_fields_by_id.items():
        email = verified_email_by_id.get(user_id, "")
        fields["account_name"] = account_names.get(email, "")
    return admin_fields_by_id


def get_user_by_id(event_id, user_id):
    try:
        return User.objects.get(id=user_id, event_id=event_id)
    except User.DoesNotExist:
        return


def get_user_by_token_id(event_id, token_id):
    try:
        return User.objects.get(token_id=token_id, event_id=event_id)
    except User.DoesNotExist:
        return


def get_user_by_client_id(event_id, client_id):
    try:
        return User.objects.get(client_id=client_id, event_id=event_id)
    except User.DoesNotExist:
        return


@database_sync_to_async
def get_public_user(event_id, id, include_admin_info=False, trait_badges_map=None):
    user = get_user_by_id(event_id, id)
    if not user:
        return None
    data = user.serialize_public(
        include_admin_info=include_admin_info,
        trait_badges_map=trait_badges_map,
        include_client_state=include_admin_info and user.type == User.UserType.KIOSK,
    )
    if include_admin_info:
        admin_fields = _resolve_admin_fields_for_users(
            event_id,
            [
                {
                    "id": user.id,
                    "token_id": user.token_id,
                    "moderation_state": user.moderation_state,
                    "email": user.email or "",
                    "wikimedia_username": user.wikimedia_username or "",
                    "profile": user.profile,
                }
            ],
        ).get(user.id, {})
        data.update(admin_fields)
    return data


@database_sync_to_async
def public_display_names(event_id, user_ids, *, reveal=False) -> dict[str, str]:
    """Current display names for these personas, masked for anonymous ones unless ``reveal``.

    Callers that cache a user id (raised hands, waiting rooms) resolve the name
    at read time so a later visibility change is respected.
    """
    ids = {int(user_id) for user_id in user_ids if str(user_id).isdigit()}
    if not ids:
        return {}
    rows = User.objects.filter(event_id=event_id, id__in=ids).values_list("id", "profile")
    return {
        str(pk): visible_display_name(profile, pk, reveal=reveal)
        for pk, profile in rows
    }


@database_sync_to_async
def get_public_users(
    event_id,
    *,
    ids=None,
    pretalx_ids=None,
    include_admin_info=False,
    trait_badges_map=None,
    include_banned=True,
    require_show_publicly=False,
    type=User.UserType.PERSON,
):
    # This method is called a lot, especially when lots of people join at once (event start, server reboot, …)
    # For performance reasons, we therefore do not initialize model instances and use serialize_public()
    if ids is not None:
        qs = User.objects.filter(id__in=ids, event_id=event_id)
    else:
        qs = User.objects.filter(event_id=event_id, deleted=False).order_by(
            "profile__display_name", "id"
        )
    if require_show_publicly:
        qs = qs.filter(show_publicly=True)
    if pretalx_ids is not None:
        qs = qs.filter(pretalx_id__in=pretalx_ids)
    if type is not None:
        qs = qs.filter(type=type)
    if not include_banned:
        qs = qs.exclude(moderation_state=User.ModerationState.BANNED)

    value_fields = (
        "id",
        "type",
        "profile",
        "deleted",
        "moderation_state",
        "token_id",
        "traits",
        "last_login",
        "pretalx_id",
        "client_state",
    )

    if include_admin_info:
        users_data = list(qs.values(*value_fields, "email", "wikimedia_username"))
    else:
        users_data = qs.values(*value_fields).iterator()

    admin_fields_by_id = (
        _resolve_admin_fields_for_users(event_id, users_data)
        if include_admin_info and users_data
        else {}
    )

    return [
        dict(
            id=str(u["id"]),
            **public_identity_fields(
                u["profile"],
                u["id"],
                u["pretalx_id"],
                include_admin_info=include_admin_info,
            ),
            deleted=u["deleted"],
            inactive=(
                u["last_login"] is None or u["last_login"] < now() - timedelta(hours=36)
            ),
            badges=(
                sorted(
                    list(
                        {
                            badge
                            for trait, badge in trait_badges_map.items()
                            if trait in u["traits"]
                        }
                    )
                )
                if trait_badges_map
                else []
            ),
            **(
                {"client_state": u["client_state"]}
                if include_admin_info and u["type"] == User.UserType.KIOSK
                else {}
            ),
            **(
                admin_fields_by_id.get(u["id"], {})
                if include_admin_info
                else {}
            ),
        )
        for u in users_data
    ]


def _account_email_for_admin_row(user_row, account_by_token):
    """Account address for a persona whose token is that account's email hash.

    A ticket or contact address can match some other account. Moderators only
    see an account name when the token identifies that account, which is the
    same rule as linking the persona for profile sync.
    """
    token = _video_token_base(user_row.get("token_id"))
    if not _is_email_hash_uid_token(token):
        return ""
    account = _ticket_lookup(account_by_token, token)
    email = (account.get("email") or "").strip().lower()
    if not email or token.upper() not in _account_email_token_ids(email):
        return ""
    profile = user_row.get("profile") if isinstance(user_row.get("profile"), dict) else {}
    contact = video_contact_email_from_profile(profile)
    if contact and contact.lower() != email:
        return ""
    return email


def _video_token_base(token_id):
    raw = (token_id or "").strip()
    if raw.endswith(":orga"):
        return raw[:-5]
    return raw


def platform_user_for_video_user(video_user):
    """Platform account for this persona when its token is that account's email hash.

    The token has to be a hash of the account address itself. A matching order
    contact email does not prove the persona belongs to that account, and a
    token that is not an email hash is not an account.
    """
    if video_user is None or not video_user.event_id or video_user.type != User.UserType.PERSON:
        return None
    base = _video_token_base(video_user.token_id)
    if not _is_email_hash_uid_token(base):
        return None
    profile = video_user.profile if isinstance(video_user.profile, dict) else {}
    contact = video_contact_email_from_profile(profile)
    account = _ticket_lookup(resolve_account_fields_by_token_ids([base]), base)
    email = (account.get("email") or "").strip()
    if not email or base.upper() not in _account_email_token_ids(email):
        return None
    if contact and contact.lower() != email.lower():
        return None
    with scopes_disabled():
        return User.objects.filter(event__isnull=True, email__iexact=email).first()


def account_fullname_for_video_user(video_user):
    """Account full name for the nav and for moderation. Empty when there is no account."""
    if video_user is None:
        return ""
    cached = getattr(video_user, "_account_fullname", None)
    if cached is not None:
        return cached
    if not getattr(video_user, "event_id", None):
        name = (getattr(video_user, "fullname", None) or "").strip()
        video_user._account_fullname = name
        return name
    platform_user = platform_user_for_video_user(video_user)
    name = (platform_user.fullname or "").strip() if platform_user else ""
    video_user._account_fullname = name
    return name


def account_profile_revision_for_video_user(video_user):
    """Internal monotonic profile revision for ordering client updates, or None if unlinked."""
    if video_user is None:
        return None
    cached = getattr(video_user, "_account_profile_revision", None)
    if cached is not None:
        return cached
    if not getattr(video_user, "event_id", None):
        profile = getattr(video_user, "profile", None)
        rev = int(profile.get("video_profile_revision") or 0) if isinstance(profile, dict) else 0
        video_user._account_profile_revision = rev
        return rev
    platform_user = platform_user_for_video_user(video_user)
    if platform_user is None:
        return None
    profile = platform_user.profile if isinstance(platform_user.profile, dict) else {}
    rev = int(profile.get("video_profile_revision") or 0)
    video_user._account_profile_revision = rev
    return rev


def account_video_users(platform_user):
    """Event video personas that belong to this platform account."""
    email = (platform_user.email or "").strip()
    if not email:
        return []
    token_ids = _account_email_token_ids(email)
    if not token_ids:
        return []
    token_query = Q()
    for token in token_ids:
        token_query |= Q(token_id=token) | Q(token_id=f"{token}:orga")
    with scopes_disabled():
        rows = (
            User.objects.filter(
                event__isnull=False,
                deleted=False,
                type=User.UserType.PERSON,
            )
            .filter(token_query)
            .select_related("event")
        )
        seen = set()
        users = []
        account_email = email.lower()
        for user in rows:
            if user.id in seen:
                continue
            contact = video_contact_email_from_profile(
                user.profile if isinstance(user.profile, dict) else {}
            ).lower()
            # A 7-character hash can collide. An explicit other contact email wins.
            if contact and contact != account_email:
                continue
            seen.add(user.id)
            users.append(user)
        return users


def _canonical_public_identity(platform_user):
    profile = platform_user.profile if isinstance(platform_user.profile, dict) else {}
    name = video_display_name_from_profile(profile)
    if not name:
        return None
    show = profile.get("video_show_publicly")
    avatar = profile.get("avatar") if isinstance(profile.get("avatar"), dict) else None
    identity = {
        "display_name": name,
        "avatar": avatar,
        "show_publicly": show if isinstance(show, bool) else None,
        # Only an explicit avatar change replaces a persona's existing avatar.
        "avatar_fill_only": True,
    }
    visibility = stored_visibility(profile)
    if visibility is not None:
        identity["video_public_visibility"] = visibility
    return identity


def _shared_show_publicly(siblings):
    """Stay public only when every linked persona is already public.

    One private persona keeps the shared profile private. No personas means
    private. An explicit account flag is applied by the caller instead.
    """
    flags = [bool(user.show_publicly) for user in siblings]
    if not flags:
        return False
    return all(flags)


def _promote_public_identity(platform_user, siblings):
    """Pick one public name from existing video personas.

    A custom name (anything other than the account name) wins over a copy of
    the account name. The most recently used custom name is the one that is kept.
    Visibility stays public only when every persona is public.
    """
    fullname = (platform_user.fullname or "").strip()
    fallback = fullname or ((platform_user.email or "").split("@")[0] if platform_user.email else "")
    named = []
    custom = []
    for user in siblings:
        profile = user.profile if isinstance(user.profile, dict) else {}
        if profile.get("video_display_name_override"):
            continue
        name = video_display_name_from_profile(profile)
        if not name:
            continue
        named.append(user)
        if not fullname or name != fullname:
            custom.append(user)

    def recent(user):
        return user.last_login or user.date_joined or now()

    pool = custom or named
    pool.sort(key=recent, reverse=True)
    chosen = pool[0] if pool else None
    display_name = (
        video_display_name_from_profile(chosen.profile if isinstance(chosen.profile, dict) else {})
        if chosen
        else fallback
    )
    avatar = None
    for user in ([chosen] if chosen else []) + [user for user in pool if user is not chosen]:
        profile = user.profile if isinstance(user.profile, dict) else {}
        if isinstance(profile.get("avatar"), dict):
            avatar = profile["avatar"]
            break
    stored_profile = platform_user.profile if isinstance(platform_user.profile, dict) else {}
    if "video_show_publicly" in stored_profile and stored_profile["video_show_publicly"] is not None:
        show_publicly = bool(stored_profile["video_show_publicly"])
    else:
        show_publicly = _shared_show_publicly(siblings)
    return {
        "display_name": display_name,
        "avatar": avatar,
        "show_publicly": show_publicly,
        # Personas that already have their own avatar keep it.
        "avatar_fill_only": True,
    }


def _profile_dict(profile):
    """Copy a JSON profile. Values that are not objects are treated as empty."""
    if isinstance(profile, dict):
        return dict(profile)
    return {}


def _store_canonical_public_identity(platform_user, identity):
    profile = _profile_dict(platform_user.profile)
    profile["display_name"] = identity["display_name"]
    if identity.get("video_public_visibility") is not None:
        profile["video_public_visibility"] = identity["video_public_visibility"]
        show = identity.get("show_publicly")
        if show is None:
            show = show_publicly_for_visibility(identity["video_public_visibility"])
        profile["video_show_publicly"] = bool(show)
    elif identity.get("show_publicly") is not None:
        show = bool(identity["show_publicly"])
        profile["video_show_publicly"] = show
        if stored_visibility(profile) is not None:
            profile["video_public_visibility"] = visibility_for_show_flag(
                show, profile["video_public_visibility"]
            )
    if identity.get("avatar") is not None:
        profile["avatar"] = identity["avatar"]
    stored = _profile_dict(platform_user.profile)
    update_fields = []
    if profile != stored:
        profile["video_profile_revision"] = int(stored.get("video_profile_revision") or 0) + 1
        platform_user.profile = profile
        update_fields.append("profile")
    show_value = profile.get("video_show_publicly")
    if isinstance(show_value, bool) and bool(platform_user.show_publicly) != show_value:
        platform_user.show_publicly = show_value
        update_fields.append("show_publicly")
    if not update_fields:
        return
    platform_user.save(update_fields=update_fields)


def _apply_public_identity(user, identity):
    # Reload under the account lock. A moderator can save this persona after
    # the sync read it, and the loaded profile would erase that edit.
    if user.pk:
        with scopes_disabled():
            locked = User.objects.select_for_update().filter(pk=user.pk).first()
        if locked is None:
            return False
        user.profile = locked.profile
        user.show_publicly = locked.show_publicly
    profile = _profile_dict(user.profile)
    name = identity["display_name"]
    avatar = identity.get("avatar")
    show = identity.get("show_publicly")
    visibility = identity.get("video_public_visibility")
    if visibility is None and show is not None and stored_visibility(profile) is not None:
        visibility = visibility_for_show_flag(bool(show), profile["video_public_visibility"])
    # An organizer rename belongs to this event until the person saves their own profile.
    keep_name = bool(profile.get("video_display_name_override"))
    changed = False if keep_name else video_display_name_from_profile(profile) != name
    if changed:
        profile["display_name"] = name
    keep_avatar = identity.get("avatar_fill_only") and isinstance(profile.get("avatar"), dict)
    if avatar is not None and not keep_avatar and profile.get("avatar") != avatar:
        profile["avatar"] = avatar
        changed = True
    if visibility is not None and profile.get("video_public_visibility") != visibility:
        profile["video_public_visibility"] = visibility
        changed = True
    fields = []
    if changed:
        user.profile = profile
        fields.append("profile")
    if show is not None and bool(user.show_publicly) != bool(show):
        user.show_publicly = bool(show)
        fields.append("show_publicly")
    if fields:
        user.save(update_fields=fields)
    return bool(fields)


def _account_personas(platform_user, current=None):
    users = account_video_users(platform_user)
    seen = set()
    ordered = []
    for user in users:
        if user.id in seen:
            continue
        seen.add(user.id)
        ordered.append(user)
    if (
        current is not None
        and current.id not in seen
        and not _persona_contact_conflicts(current, platform_user.email)
    ):
        with scopes_disabled():
            fresh_current = User.objects.filter(pk=current.pk).select_related("event").first()
        ordered.append(fresh_current if fresh_current is not None else current)
    return ordered


def _persona_update_payload(user, account_name):
    if getattr(user, "_account_fullname", None) is None:
        user._account_fullname = account_name or ""
    config = user.event.config if user.event_id and user.event is not None else None
    trait_badges_map = config.get("trait_badges_map") if isinstance(config, dict) else None
    return user.serialize_public(
        trait_badges_map=trait_badges_map,
        include_client_state=True,
        include_personal_data=True,
    )


def _schedule_persona_refresh(user, account_name, revision=None):
    """Tell connected clients after commit so they do not reload a stale row."""
    user_pk = user.pk
    group = GROUP_USER.format(id=user_pk)

    def send():
        layer = get_channel_layer()
        if layer is None:
            return
        try:
            with scopes_disabled():
                fresh_user = User.objects.filter(pk=user_pk).select_related("event").first()
            if fresh_user is None:
                return
            fresh_user._account_fullname = account_name or ""
            payload = _persona_update_payload(fresh_user, account_name)
            if revision is not None:
                payload["profile_revision"] = revision
            async_to_sync(layer.group_send)(
                group,
                {
                    "type": "user.broadcast",
                    "event_type": "user.updated",
                    "data": payload,
                    "socket": None,
                },
            )
        except (RedisError, ChannelFull, OSError):
            logger.warning("Could not notify connected video clients of a profile change")

    send.persona_profile_refresh = True
    on_commit(send)


def _schedule_public_profile_invalidation(personas):
    """After commit, tell everyone in each persona's event to refetch that persona.

    Only ids are sent, so each client reloads the user through ``user.fetch``
    with its own permissions and never receives a stale or unmasked profile.
    """
    targets = {
        (user.event_id, user.pk)
        for user in personas
        if isinstance(user.pk, int) and isinstance(user.event_id, int)
    }
    if not targets:
        return

    def send():
        layer = get_channel_layer()
        if layer is None:
            return
        for event_id, user_pk in targets:
            try:
                async_to_sync(layer.group_send)(
                    GROUP_EVENT.format(id=event_id),
                    {"type": "user.public_profile.changed", "id": str(user_pk)},
                )
            except (RedisError, ChannelFull, OSError):
                logger.warning("Could not notify event %s of a public profile change", event_id)

    on_commit(send)


def _fanout_public_identity(platform_user, identity, current=None, personas=None, notify_all=False):
    ordered = list(personas) if personas is not None else _account_personas(platform_user, current)
    changed_personas = [user for user in ordered if _apply_public_identity(user, identity)]
    if changed_personas or notify_all:
        account_name = (platform_user.fullname or "").strip()
        stored = platform_user.profile if isinstance(platform_user.profile, dict) else {}
        revision = int(stored.get("video_profile_revision") or 0)
        for user in ordered:
            _schedule_persona_refresh(user, account_name, revision=revision)
    if changed_personas:
        _schedule_public_profile_invalidation(changed_personas)
    return ordered


def _lock_platform_account(platform_user):
    """Lock the account row so sync and a privacy toggle cannot pass each other.

    The caller must already be inside a transaction. The returned row is the
    current database state, not the object the caller loaded earlier.
    """
    if platform_user is None or not platform_user.pk or platform_user.event_id:
        return None
    with scopes_disabled():
        return (
            User.objects.select_for_update()
            .filter(pk=platform_user.pk, event__isnull=True)
            .first()
        )


def sync_video_user_with_account_profile(video_user, platform_user=None):
    """Copy the account public profile onto this video persona and its siblings.

    Ticket-only personas with no platform account are left unchanged.
    The account row is locked from the visibility read through the persona writes.
    """
    if (
        video_user is None
        or video_user.type != User.UserType.PERSON
        or not video_user.event_id
        or video_user.deleted
    ):
        return video_user
    if platform_user is None:
        platform_user = platform_user_for_video_user(video_user)
    if platform_user is None or platform_user.event_id or _persona_contact_conflicts(video_user, platform_user.email):
        video_user._account_fullname = ""
        return video_user
    with atomic():
        platform_user = _lock_platform_account(platform_user)
        if platform_user is None:
            video_user._account_fullname = ""
            return video_user
        video_user._account_fullname = (platform_user.fullname or "").strip()
        identity = _canonical_public_identity(platform_user)
        personas = None
        if identity is None or identity.get("show_publicly") is None:
            personas = _account_personas(platform_user, video_user)
            if identity is None:
                identity = _promote_public_identity(platform_user, personas)
                if not identity["display_name"]:
                    return video_user
            else:
                identity["show_publicly"] = _shared_show_publicly(personas)
            _store_canonical_public_identity(platform_user, identity)
        ordered = _fanout_public_identity(
            platform_user,
            identity,
            current=video_user,
            personas=personas,
        )
        for user in ordered:
            if user.id == video_user.id:
                video_user.profile = user.profile
                video_user.show_publicly = user.show_publicly
                break
        video_user._account_profile_revision = int(
            (platform_user.profile or {}).get("video_profile_revision") or 0
        )
    return video_user


def _store_persona_visibility(user, visibility):
    """Write the visibility enum and flag onto one persona row it has locked."""
    show = show_publicly_for_visibility(visibility)
    profile = _profile_dict(user.profile)
    fields = []
    if profile.get("video_public_visibility") != visibility:
        profile["video_public_visibility"] = visibility
        user.profile = profile
        fields.append("profile")
    if bool(user.show_publicly) != show:
        user.show_publicly = show
        fields.append("show_publicly")
    if fields:
        user.save(update_fields=fields)
    return fields


def _locked_persona(user):
    with scopes_disabled():
        return (
            User.objects.select_for_update(of=("self",))
            .filter(pk=user.pk)
            .select_related("event")
            .first()
        )


def publish_video_visibility(video_user, visibility=None):
    """Store this persona's visibility on the account and every linked persona.

    Name and avatar are not written. ``visibility`` is the Public, Anonymous or
    Private choice. Without it, the legacy ``show_publicly`` flag the caller set
    is mapped onto the enum, so a hide and show cycle keeps Anonymous only when
    it was already chosen. Connected clients are notified so another open video
    area does not keep the previous state.
    """
    if video_user is None:
        return video_user
    if visibility is not None:
        video_user.show_publicly = show_publicly_for_visibility(visibility)
    show = bool(video_user.show_publicly)
    if video_user.type != User.UserType.PERSON or not video_user.event_id:
        if video_user.pk:
            video_user.save(update_fields=["show_publicly"])
        return video_user
    with atomic():
        platform_user = platform_user_for_video_user(video_user)
        if platform_user is not None and not _persona_contact_conflicts(video_user, platform_user.email):
            platform_user = _lock_platform_account(platform_user)
        else:
            platform_user = None
        if platform_user is None:
            desired = visibility or visibility_for_show_flag(show, stored_visibility(video_user.profile))
            locked = _locked_persona(video_user)
            if locked is not None:
                if _store_persona_visibility(locked, desired):
                    _schedule_public_profile_invalidation([locked])
                    _schedule_persona_refresh(locked, "", revision=None)
                video_user.profile = locked.profile
                video_user.show_publicly = locked.show_publicly
            return video_user
        stored = _profile_dict(platform_user.profile)
        desired = visibility or visibility_for_show_flag(show, stored.get("video_public_visibility"))
        account_fields = []
        if (
            stored.get("video_show_publicly") is not show
            or stored.get("video_public_visibility") != desired
        ):
            stored["video_show_publicly"] = show
            stored["video_public_visibility"] = desired
            stored["video_profile_revision"] = int(stored.get("video_profile_revision") or 0) + 1
            platform_user.profile = stored
            account_fields.append("profile")
        if bool(platform_user.show_publicly) != show:
            platform_user.show_publicly = show
            account_fields.append("show_publicly")
        if account_fields:
            platform_user.save(update_fields=account_fields)
        account_name = (platform_user.fullname or "").strip()
        video_user._account_fullname = account_name
        revision = int(stored.get("video_profile_revision") or 0)
        video_user._account_profile_revision = revision
        changed_personas = []
        updated_personas = []
        for user in _account_personas(platform_user, video_user):
            # Lock order matches update_user: account row first, then the persona.
            locked = _locked_persona(user)
            if locked is None:
                continue
            fields = _store_persona_visibility(locked, desired)
            if fields:
                updated_personas.append(locked)
            if locked.id == video_user.id:
                video_user.profile = locked.profile
                video_user.show_publicly = locked.show_publicly
            elif "show_publicly" in fields:
                changed_personas.append(locked)
            _schedule_persona_refresh(locked, account_name, revision=revision)
        _schedule_public_profile_invalidation(updated_personas)
        video_user._visibility_changed_personas = changed_personas
    return video_user


def video_visibility_room_targets(video_user, previous_show):
    """Open rooms for this user and every linked persona whose visibility changed."""
    personas = []
    if bool(previous_show) != bool(getattr(video_user, "show_publicly", False)):
        personas.append(video_user)
    for persona in getattr(video_user, "_visibility_changed_personas", None) or []:
        if persona.pk != video_user.pk:
            personas.append(persona)
    notes = []
    for persona in personas:
        room_ids = list(
            RoomView.objects.filter(user=persona, end__isnull=True)
            .values_list("room_id", flat=True)
            .distinct()
        )
        if room_ids:
            notes.append((persona, room_ids))
    return notes


def video_visibility_room_messages(video_user, previous_show):
    """Viewer packets with the event loaded while synchronous ORM is allowed."""
    messages = []
    for persona, room_ids in video_visibility_room_targets(video_user, previous_show):
        config = {}
        if persona.event_id:
            event = persona.event
            if event is not None:
                config = event.config or {}
        trait_badges_map = config.get("trait_badges_map") if isinstance(config, dict) else None
        revision = account_profile_revision_for_video_user(persona)
        msg = {
            "user_id": str(persona.id),
            "user": persona.serialize_public(trait_badges_map=trait_badges_map),
            "room_ids": [str(room_id) for room_id in room_ids],
        }
        if revision is not None:
            msg["profile_revision"] = revision
        messages.append(msg)
    return messages


def account_public_profile_defaults(platform_user):
    """Name and visibility the account settings form would save, without writing.

    When the account has no stored public identity yet, this reads linked video
    personas so the form does not offer the account full name and Private.
    """
    profile = platform_user.profile if isinstance(platform_user.profile, dict) else {}
    name = video_display_name_from_profile(profile)
    has_visibility = stored_visibility(profile) is not None or isinstance(
        profile.get("video_show_publicly"), bool
    )
    promoted = None
    if not name or not has_visibility:
        personas = account_video_users(platform_user)
        if personas:
            promoted = _promote_public_identity(platform_user, personas)
    if not name and promoted:
        name = promoted.get("display_name") or ""
    if not name:
        name = (platform_user.fullname or "").strip()
    if has_visibility:
        visibility = resolve_visibility(profile)
    elif promoted and promoted.get("show_publicly"):
        visibility = VISIBILITY_PUBLIC
    elif not promoted and platform_user.show_publicly:
        visibility = VISIBILITY_PUBLIC
    else:
        visibility = VISIBILITY_PRIVATE
    return name, visibility


def set_account_show_publicly(platform_user, show_publicly: bool):
    """Toggle an account's legacy ``show_publicly`` flag while keeping visibility and personas in sync."""
    show = bool(show_publicly)
    with atomic():
        platform_user = _lock_platform_account(platform_user)
        if platform_user is None:
            return platform_user
        stored = _profile_dict(platform_user.profile)
        current_visibility = stored_visibility(stored)
        # Disabling starred sharing must not turn an Anonymous account into Private (which unmasks identity).
        if not show and current_visibility == VISIBILITY_ANONYMOUS:
            desired = VISIBILITY_ANONYMOUS
        else:
            desired = visibility_for_show_flag(show, current_visibility)
        account_fields = []
        if (
            stored.get("video_show_publicly") is not show
            or stored.get("video_public_visibility") != desired
        ):
            stored["video_show_publicly"] = show
            stored["video_public_visibility"] = desired
            stored["video_profile_revision"] = int(stored.get("video_profile_revision") or 0) + 1
            platform_user.profile = stored
            account_fields.append("profile")
        if bool(platform_user.show_publicly) != show:
            platform_user.show_publicly = show
            account_fields.append("show_publicly")
        if account_fields:
            platform_user.save(update_fields=account_fields)
        account_name = (platform_user.fullname or "").strip()
        revision = int(stored.get("video_profile_revision") or 0)
        personas = _account_personas(platform_user)
        previous_show = {user.id: bool(user.show_publicly) for user in personas}
        updated_personas = []
        for user in personas:
            locked = _locked_persona(user)
            if locked is None:
                continue
            persona_profile = _profile_dict(locked.profile)
            persona_fields = []
            if persona_profile.get("video_public_visibility") != desired:
                persona_profile["video_public_visibility"] = desired
                locked.profile = persona_profile
                persona_fields.append("profile")
            if bool(locked.show_publicly) != show:
                locked.show_publicly = show
                persona_fields.append("show_publicly")
            if persona_fields:
                locked.save(update_fields=persona_fields)
                updated_personas.append(locked)
            _schedule_persona_refresh(locked, account_name, revision=revision)
        if updated_personas:
            _schedule_public_profile_invalidation(updated_personas)
            persona_ids = [user.pk for user in updated_personas]
            on_commit(lambda: _notify_public_profile_rooms(persona_ids, previous_show))
    return platform_user


def save_account_public_profile(platform_user, *, display_name, visibility, avatar=None):
    """Store public profile settings on the account and sync linked video personas.

    ``avatar`` is an explicit choice from the settings form and replaces every
    persona avatar. Without one, the account avatar (or one promoted from a
    persona) only fills personas that have none.
    """
    identity = {
        "display_name": display_name,
        "video_public_visibility": visibility,
        "show_publicly": show_publicly_for_visibility(visibility),
    }
    superseded_avatar_urls = []
    with atomic():
        platform_user = _lock_platform_account(platform_user)
        if platform_user is None:
            return platform_user
        # Re-saving an unchanged Anonymous choice keeps starred sharing off if the user disabled it.
        if (
            visibility == VISIBILITY_ANONYMOUS
            and stored_visibility(platform_user.profile) == VISIBILITY_ANONYMOUS
            and not platform_user.show_publicly
        ):
            identity["show_publicly"] = False
        personas = _account_personas(platform_user)
        if avatar is None:
            # Read under the lock so a concurrent avatar edit is not reverted.
            profile = _profile_dict(platform_user.profile)
            avatar = profile.get("avatar") if isinstance(profile.get("avatar"), dict) else None
            if avatar is None and personas:
                promoted = _promote_public_identity(platform_user, personas)
                avatar = promoted.get("avatar") if isinstance(promoted.get("avatar"), dict) else None
            identity["avatar_fill_only"] = True
        else:
            # Capture only the URLs replaced under this lock so concurrent uploads survive.
            old_account_url = profile_avatar_url(platform_user.profile)
            if old_account_url:
                superseded_avatar_urls.append(old_account_url)
            for persona in personas:
                old_persona_url = profile_avatar_url(persona.profile)
                if old_persona_url:
                    superseded_avatar_urls.append(old_persona_url)
        if avatar is not None:
            identity["avatar"] = avatar
        previous_show = {user.id: bool(user.show_publicly) for user in personas}
        _store_canonical_public_identity(platform_user, identity)
        ordered = _fanout_public_identity(
            platform_user,
            identity,
            personas=personas,
            notify_all=True,
        )
        persona_ids = [user.pk for user in ordered]
        on_commit(lambda: _notify_public_profile_rooms(persona_ids, previous_show))
        if superseded_avatar_urls:
            keep_url = profile_avatar_url({"avatar": avatar})
            cleanup_urls = list(dict.fromkeys(superseded_avatar_urls))
            account_pk = platform_user.pk

            def _cleanup_unreferenced_avatars():
                with scopes_disabled(), atomic():
                    fresh_account = User.objects.select_for_update().filter(pk=account_pk).first()
                    if fresh_account is None:
                        return
                    referenced = {keep_url} if keep_url else set()
                    account_url = profile_avatar_url(fresh_account.profile)
                    if account_url:
                        referenced.add(account_url)
                    for linked in _account_personas(fresh_account):
                        linked_url = profile_avatar_url(linked.profile)
                        if linked_url:
                            referenced.add(linked_url)
                    unreferenced = [url for url in cleanup_urls if url not in referenced]
                    if unreferenced:
                        delete_public_avatars(fresh_account, keep_url=keep_url, urls=unreferenced)

            on_commit(_cleanup_unreferenced_avatars)
    return platform_user


def _notify_public_profile_rooms(persona_ids, previous_show):
    """Refresh attendee room lists after an account public-profile save.

    Personas are reloaded here, after commit, so a later save that committed
    first is not overwritten by the state this save captured.
    """
    layer = get_channel_layer()
    if layer is None or not persona_ids:
        return
    with scopes_disabled():
        personas = list(User.objects.filter(pk__in=persona_ids).select_related("event"))
        open_rooms = {}
        for user_id, room_id in (
            RoomView.objects.filter(user_id__in=persona_ids, end__isnull=True)
            .values_list("user_id", "room_id")
            .distinct()
        ):
            open_rooms.setdefault(user_id, []).append(room_id)
    for persona in personas:
        room_ids = open_rooms.get(persona.id)
        if not room_ids:
            continue
        # Read the account revision before reloading the persona row so a message
        # never pairs a newer revision with an older profile snapshot.
        revision = account_profile_revision_for_video_user(persona)
        with scopes_disabled():
            fresh_persona = User.objects.filter(pk=persona.id).select_related("event").first()
        if fresh_persona is None:
            continue
        currently_shown = bool(fresh_persona.show_publicly)
        was_shown = bool(previous_show.get(fresh_persona.id, currently_shown))
        config = fresh_persona.event.config if fresh_persona.event_id and fresh_persona.event is not None else {}
        trait_badges_map = config.get("trait_badges_map") if isinstance(config, dict) else None
        for room_id in room_ids:
            try:
                if currently_shown:
                    payload = {
                        "type": "room.viewer.added",
                        "user": fresh_persona.serialize_public(trait_badges_map=trait_badges_map),
                        "_show_publicly": True,
                        "_room": str(room_id),
                    }
                    if revision is not None:
                        payload["profile_revision"] = revision
                    async_to_sync(layer.group_send)(GROUP_ROOM_VIEWERS.format(id=room_id), payload)
                elif was_shown:
                    payload = {
                        "type": "room.viewer.removed",
                        "user_id": str(fresh_persona.id),
                        "_show_publicly": False,
                        "_visibility_changed": True,
                        "_room": str(room_id),
                    }
                    if revision is not None:
                        payload["profile_revision"] = revision
                    async_to_sync(layer.group_send)(GROUP_ROOM_VIEWERS.format(id=room_id), payload)
            except (RedisError, ChannelFull, OSError):
                logger.warning("Could not notify room %s of a public profile change", room_id)


def publish_video_public_profile(video_user, include_visibility=False):
    """Store this persona's public name and avatar on the account.

    Visibility is included only when the caller is changing it. An empty
    display name does not restore the account's previous visibility, and a
    visibility-only update does not rewrite the stored name or avatar.
    """
    if video_user is None or video_user.type != User.UserType.PERSON or not video_user.event_id:
        return video_user
    platform_user = platform_user_for_video_user(video_user)
    if platform_user is None:
        return video_user
    profile = video_user.profile if isinstance(video_user.profile, dict) else {}
    name = video_display_name_from_profile(profile)
    if not name:
        if include_visibility:
            return publish_video_visibility(video_user)
        return sync_video_user_with_account_profile(video_user, platform_user)
    with atomic():
        platform_user = _lock_platform_account(platform_user)
        if platform_user is None:
            return video_user
        avatar = profile.get("avatar") if isinstance(profile.get("avatar"), dict) else None
        # Do not let a stale Video form republish a managed public photo that was deleted.
        avatar_url = profile_avatar_url({"avatar": avatar})
        if avatar_url:
            managed_path = public_avatar_path_for_url(platform_user, avatar_url)
            if managed_path and not default_storage.exists(managed_path):
                avatar = None
                cleaned_profile = _profile_dict(video_user.profile)
                if "avatar" in cleaned_profile:
                    cleaned_profile.pop("avatar", None)
                    video_user.profile = cleaned_profile
                    video_user.save(update_fields=["profile"])
        identity = {
            "display_name": name,
            "avatar": avatar,
            "show_publicly": bool(video_user.show_publicly) if include_visibility else None,
        }
        _store_canonical_public_identity(platform_user, identity)
        video_user._account_fullname = (platform_user.fullname or "").strip()
        _fanout_public_identity(platform_user, identity, current=video_user, notify_all=True)
    return video_user


def get_user(
    event=None,
    *,
    with_id=None,
    with_token=None,
    with_client_id=None,
    with_invite_token=None,
    with_platform_user=None,
    with_session_key=None,
    is_organizer=False,
):
    if with_id:
        user = get_user_by_id(event.id, with_id)
        return user

    token_id = None
    anonymous_invite = None
    token_traits = None
    if with_platform_user:
        from eventyay.eventyay_common.utils import encode_email
        from eventyay.eventyay_common.video.permissions import video_attendee_trait
        from eventyay.eventyay_common.video.traits_sync import (
            apply_live_team_video_traits,
            is_platform_event_admin,
        )

        token_id = encode_email(with_platform_user.email)
        base_traits = ['attendee', video_attendee_trait(event.slug)]
        if is_organizer:
            token_id = f"{token_id}:orga"
            permission_set = with_platform_user.get_event_permission_set(event.organizer, event)
            is_event_admin = is_platform_event_admin(with_platform_user, session_key=with_session_key)
            if is_event_admin:
                base_traits.extend(['admin', f'eventyay-video-event-{event.slug}-organizer'])
            elif permission_set:
                base_traits.append(f'eventyay-video-event-{event.slug}-organizer')

            token_traits = apply_live_team_video_traits(
                event, token_id, base_traits, platform_user=with_platform_user, session_key=with_session_key
            )
        else:
            # On attendee side, account MUST ONLY have attendee traits!
            token_traits = base_traits

        user = get_user_by_token_id(event.id, token_id)
        if not user:
            user = create_user(
                event_id=event.id,
                token_id=token_id,
                traits=token_traits,
                profile={
                    'display_name': with_platform_user.fullname or with_platform_user.email.split('@')[0],
                    'contact_email': with_platform_user.email,
                },
            )
            return sync_video_user_with_account_profile(user, with_platform_user)
    elif with_token:
        from eventyay.eventyay_common.video.permissions import video_attendee_trait
        from eventyay.eventyay_common.video.traits_sync import apply_live_team_video_traits

        if is_organizer:
            token_id = f"{with_token['uid']}:orga"
            # Team Video traits must follow live Organizer → Teams grants, not a cached JWT.
            token_traits = apply_live_team_video_traits(
                event, token_id, with_token.get("traits")
            )
        else:
            token_id = with_token["uid"]
            # On attendee side, attendee sessions only have attendee traits.
            # Strip any organizer, admin, or moderator traits.
            raw_traits = with_token.get("traits") or []
            from eventyay.eventyay_common.video.permissions import managed_video_trait_values
            managed_traits = managed_video_trait_values(event.slug)
            token_traits = [
                t for t in raw_traits
                if isinstance(t, str)
                and t != 'admin'
                and t not in managed_traits
                and not (t.endswith('-organizer') or t.endswith('-moderator') or t.endswith('-video-moderator'))
            ]
            attendee_trait = video_attendee_trait(event.slug)
            if 'attendee' not in token_traits:
                token_traits.append('attendee')
            if attendee_trait not in token_traits:
                token_traits.append(attendee_trait)
        user = get_user_by_token_id(event.id, token_id)
    elif with_client_id:
        user = get_user_by_client_id(event.id, with_client_id)
        if not user and with_invite_token:
            try:
                anonymous_invite = AnonymousInvite.objects.get(
                    short_token=with_invite_token,
                    event=event,
                    expires__gte=now(),
                )
            except AnonymousInvite.DoesNotExist:
                return None
    else:
        raise Exception(
            "get_user was called without valid with_token, with_id, with_platform_user or with_client_id"
        )

    if user:
        if with_token or with_platform_user:
            if set(user.traits or []) != set(token_traits or []):
                update_user(event.id, id=user.id, traits=token_traits, serialize=False)
                user = get_user_by_id(event.id, user.id)
            if token_id:
                apply_video_jwt_contact_to_profile(user, event.id, token_id)
        if with_token or with_platform_user:
            return sync_video_user_with_account_profile(user, with_platform_user)
        return user

    traits = token_traits if with_token else None
    if not anonymous_invite and not event.has_permission_implicit(
        traits=traits or [],
        permissions=[Permission.EVENT_VIEW],
    ):
        # There is no chance this user gets in, we want to do an early out to prevent empty
        # user profiles from being created
        return

    if token_id:
        contact_email = resolve_video_jwt_contact_email(event.id, token_id)
        profile = with_token.get("profile") if with_token else None
        if contact_email:
            profile = dict(profile or {})
            profile["contact_email"] = contact_email
        user = create_user(
            event_id=event.id,
            token_id=token_id,
            profile=profile,
            traits=traits,
            pretalx_id=with_token.get("pretalx_id") if with_token else None,
        )
        return sync_video_user_with_account_profile(user)
    else:
        user = create_user(
            event_id=event.id,
            client_id=with_client_id,
            anonymous_invite=anonymous_invite,
            traits=traits,
        )
    return user


def create_user(
    event_id,
    *,
    token_id=None,
    client_id=None,
    traits=None,
    profile=None,
    pretalx_id=None,
    anonymous_invite=None,
):
    kwargs = {}
    if anonymous_invite:
        kwargs.update(
            {
                "type": User.UserType.ANONYMOUS,
                "show_publicly": False,
            }
        )
    user = User.objects.create(
        event_id=event_id,
        token_id=token_id,
        client_id=client_id,
        pretalx_id=pretalx_id,
        traits=traits or [],
        profile=profile or {},
        **kwargs,
    )
    if anonymous_invite:
        user.event_grants.create(event_id=event_id, role="__anonymous_event")
        user.room_grants.create(
            event_id=event_id,
            room_id=anonymous_invite.room_id,
            role="__anonymous_room",
        )
    return user


@atomic
def update_user(
    event_id,
    id,
    *,
    traits=None,
    data=None,
    is_admin=False,
    serialize=True,
    by_user=None,
):
    # TODO: Exception handling
    # Lock the account before this persona. Sync locks the account and then
    # writes personas, so the opposite order deadlocks.
    if not is_admin and isinstance((data or {}).get("profile"), dict):
        with scopes_disabled():
            preview = User.objects.filter(id=id, event_id=event_id).first()
        if (
            preview is not None
            and preview.event_id
            and preview.type == User.UserType.PERSON
        ):
            account = platform_user_for_video_user(preview)
            if account is not None:
                _lock_platform_account(account)
    user = (
        User.objects.select_related("event")
        .select_for_update()
        .get(id=id, event_id=event_id)
    )
    actor = by_user if by_user is not None else (None if is_admin else user)

    if traits is not None:
        if user.traits != traits:
            AuditLog.objects.create(
                event_id=event_id,
                user=by_user,
                type="auth.user.traits.changed",
                data={
                    "object": str(user.pk),
                    "old": user.traits,
                    "new": traits,
                },
            )
            user.traits = traits
        user.save(update_fields=["traits"])

    if data is not None:
        save_fields = []
        if "profile" in data and not isinstance(data["profile"], dict):
            raise ConsumerException("user.profile.invalid", "Profile must be an object.")
        if (
            "profile" in data
            and data["profile"].get("display_name") is not None
            and not isinstance(data["profile"].get("display_name"), str)
        ):
            raise ConsumerException("user.profile.invalid", "Display name must be a string.")
        if "profile" in data:
            stored = user.profile if isinstance(user.profile, dict) else {}
            # Clients send the whole profile back, so an invalid value stored by
            # older code must not block saving the other values.
            fields = data["profile"].get("fields", {})
            if not isinstance(fields, dict) and ("fields" not in stored or fields != stored["fields"]):
                raise ConsumerException("user.profile.invalid", "Profile fields must be an object.")
            # Server-only keys are set from the ticket, never by the client.
            profile = {k: v for k, v in data["profile"].items() if k not in PRIVATE_PROFILE_KEYS}
            profile.update({k: v for k, v in stored.items() if k in PRIVATE_PROFILE_KEYS})
            old_name = video_display_name_from_profile(stored)
            new_name = video_display_name_from_profile(profile)
            if is_admin:
                if new_name != old_name:
                    profile["video_display_name_override"] = True
            else:
                profile.pop("video_display_name_override", None)
            data = {**data, "profile": profile}
        if "profile" in data and data["profile"] != user.profile:
            AuditLog.objects.create(
                event_id=event_id,
                user=actor,
                type="auth.user.profile.changed",
                data={
                    "object": str(user.pk),
                    "old": user.profile,
                    "new": data["profile"],
                    "is_admin": is_admin,
                },
            )

            # TODO: Anything we want to validate here?
            user.profile = data.get("profile")
            save_fields.append("profile")

        if is_admin and "pretalx_id" in data and data["pretalx_id"] != user.pretalx_id:
            AuditLog.objects.create(
                event_id=event_id,
                user=actor,
                type="auth.user.pretalx_id.changed",
                data={
                    "object": str(user.pk),
                    "old": user.pretalx_id,
                    "new": data["pretalx_id"],
                },
            )
            user.pretalx_id = data.get("pretalx_id")
            save_fields.append("pretalx_id")

        if (
            not is_admin
            and "client_state" in data
            and data["client_state"] != user.client_state
        ) or (
            is_admin
            and user.type == User.UserType.KIOSK
            and "client_state" in data
            and data["client_state"] != user.client_state
        ):
            user.client_state = data.get("client_state")
            save_fields.append("client_state")
            # Legacy eventyay-talk favourite syncing was removed.

        if save_fields:
            user.save(update_fields=save_fields)
        if "profile" in save_fields:
            _schedule_public_profile_invalidation([user])
        # Event moderators may edit this persona only. Account-wide publication
        # is the person's own profile save.
        if "profile" in save_fields and not is_admin:
            user = publish_video_public_profile(user)

    # Cache the revision while this call is still synchronous. The live
    # broadcast reads it so clients can order the update.
    account_profile_revision_for_video_user(user)
    return (
        user.serialize_public(
            trait_badges_map=user.event.config.get("trait_badges_map")
        )
        if serialize
        else user
    )


def video_broadcast_payload(user, payload):
    """Add the current profile revision to an update for this user's clients.

    A client that already has a revision ignores profile fields when the update
    does not carry one. Moderator edits keep the current revision, so that
    value has to be sent with the update.
    """
    revision = getattr(user, "_account_profile_revision", None)
    if revision is None:
        return payload
    return {**payload, "profile_revision": revision}



def start_view(user: User, delete=False):
    # The majority of EventView that go "abandoned" (i.e. ``end`` is never set) are likely caused by server
    # crashes or restarts, in which case ``end`` can't be set. However, after a server crash, the client
    # either reconnects automatically or the user will attempt a reconnect themselves through a page reload,
    # so the most likely end of the previous session is "just before this", and the best assumption is to set
    # the end to "now".
    #
    # Obviously, this is wrong whenever a user has multiple sessions open, e.g. if the same user has the room
    # open in browser A and then opens the same room in browser B, this will set the ``end`` for the session
    # in browser A, even though it's already running. It doesn't matter, though! First, for all our statistics
    # we only count unique users and the result "this user was present at the time" is still correct. Second,
    # the way ``end_view`` is implemented, the session from browser A will still be corrected with the accurate
    # time as soon as browser A leaves.
    previous = EventView.objects.filter(
        user=user, event_id=user.event_id, end__isnull=True
    )
    if delete:
        previous.delete()
    else:
        previous.update(end=now())
    r = EventView.objects.create(event_id=user.event_id, user=user)
    return r


def end_view(view: EventView, delete=False):
    if delete:
        if view.pk:
            view.delete()
    else:
        view.end = now()
        view.save()


LoginResult = namedtuple(
    "LoginResult",
    "user event_config chat_channels chat_notification_counts view",
)


class AuthError(Exception):
    def __init__(self, code):
        self.code = code
        if code == 'auth.missing_token':
            return
        log_event('video', 'live.auth', OUTCOME_FAILURE, error_code=code if is_safe_identifier(code) else 'auth_error')


def login(
    *,
    event=None,
    token=None,
    client_id=None,
    invite_token=None,
    platform_user=None,
    session_key=None,
    is_organizer=False,
) -> LoginResult:
    from .chat import ChatService
    from .event import get_event_config_for_user

    user = get_user(
        event=event,
        with_client_id=client_id,
        with_token=token,
        with_invite_token=invite_token,
        with_platform_user=platform_user,
        with_session_key=session_key,
        is_organizer=is_organizer,
    )

    if user and user.is_banned:
        raise AuthError("auth.denied")

    if not user or not event.has_permission(
        user=user, permission=Permission.EVENT_VIEW
    ):
        if token:
            raise AuthError("auth.denied")
        else:
            raise AuthError("auth.missing_token")

    event_config_obj = getattr(event, "config", None) or {}
    track_event_views = bool(event_config_obj.get("track_event_views", True))

    user.last_login = now()
    user.save(update_fields=["last_login"])

    if track_event_views:
        view = start_view(user)
    else:
        view = None

    return LoginResult(
        user=user,
        event_config=get_event_config_for_user(event, user),
        chat_channels=ChatService(event).get_channels_for_user(
            user.pk, is_volatile=False
        ),
        chat_notification_counts=ChatService(event).get_notification_counts(user.pk),
        view=view,
    )


@database_sync_to_async
@atomic
def get_blocked_users(user, event) -> bool:
    return [
        u.serialize_public(trait_badges_map=event.config.get("trait_badges_map"))
        for u in user.blocked_users.all()
    ]


@database_sync_to_async
@atomic
def set_user_banned(event, user_id, by_user) -> bool:
    user = get_user_by_id(event_id=event.pk, user_id=user_id)
    if not user:
        return False
    user.moderation_state = User.ModerationState.BANNED
    user.save(update_fields=["moderation_state"])

    AuditLog.objects.create(
        event=event,
        user=by_user,
        type="auth.user.banned",
        data={
            "object": user_id,
        },
    )
    return True


@database_sync_to_async
@atomic
def delete_user(event, user_id, by_user) -> bool:
    user = get_user_by_id(event_id=event.pk, user_id=user_id)
    if not user:
        return False
    user.soft_delete()

    AuditLog.objects.create(
        event=event,
        user=by_user,
        type="auth.user.deleted",
        data={
            "object": user_id,
        },
    )
    return True


@database_sync_to_async
@atomic
def set_user_silenced(event, user_id, by_user) -> bool:
    user = get_user_by_id(event_id=event.pk, user_id=user_id)
    if not user:
        return False
    if user.moderation_state == User.ModerationState.BANNED:
        return True
    user.moderation_state = User.ModerationState.SILENCED
    user.save(update_fields=["moderation_state"])
    AuditLog.objects.create(
        event=event,
        user=by_user,
        type="auth.user.silenced",
        data={
            "object": user_id,
        },
    )
    return True


@database_sync_to_async
@atomic
def set_user_free(event, user_id, by_user) -> bool:
    user = get_user_by_id(event_id=event.pk, user_id=user_id)
    if not user:
        return False
    user.moderation_state = User.ModerationState.NONE
    user.save(update_fields=["moderation_state"])
    AuditLog.objects.create(
        event=event,
        user=by_user,
        type="auth.user.reactivated",
        data={
            "object": user_id,
        },
    )
    return True


@database_sync_to_async
@atomic
def block_user(event, blocking_user: User, blocked_user_id) -> bool:
    blocked_user = get_user_by_id(event_id=event.pk, user_id=blocked_user_id)
    if not blocked_user:
        return False

    blocking_user.blocked_users.add(blocked_user)
    blocked_user.touch()
    AuditLog.objects.create(
        event=event,
        user=blocking_user,
        type="auth.user.blocked",
        data={
            "object": blocked_user_id,
        },
    )
    return True


@database_sync_to_async
@atomic
def unblock_user(event, blocking_user: User, blocked_user_id) -> bool:
    blocked_user = get_user_by_id(event_id=event.pk, user_id=blocked_user_id)
    if not blocked_user:
        return False

    blocking_user.blocked_users.remove(blocked_user)
    blocked_user.touch()
    AuditLog.objects.create(
        event=event,
        user=blocking_user,
        type="auth.user.unblocked",
        data={
            "object": blocked_user_id,
        },
    )
    return True


def _chat_contacts_q(user, event=None):
    """Match people visible in chats the requester can still read."""
    event = event or user.event
    with scope(event=event):
        readable_room_ids = []
        legacy_member_room_ids = []
        for room in event.rooms.filter(deleted=False, channel__isnull=False):
            native = next((m for m in (room.module_config or []) if m["type"] == "chat.native"), None)
            if native is None or not event.has_permission(user=user, permission=Permission.ROOM_CHAT_READ, room=room):
                continue
            readable_room_ids.append(room.pk)
            # Historical memberships lack forced-join provenance. Only use them where
            # the room's membership events are actually visible in chat history.
            config = native.get("config")
            volatile = isinstance(config, dict) and config.get("volatile", False)
            if not room.force_join and not volatile:
                legacy_member_room_ids.append(room.pk)

        direct_enabled = (event.config or {}).get("live_features", {}).get("direct_messaging", False)
        eligible_channels = Q(channel__room__in=readable_room_ids)
        sender_channels = Q(channel__room__in=readable_room_ids)
        if direct_enabled:
            eligible_channels |= Q(channel__room__isnull=True)
        joined_channel_ids = Membership.objects.filter(
            eligible_channels,
            channel__event=event,
            user=user,
            hidden=False,
        ).values("channel_id")
        if direct_enabled:
            sender_channels |= Q(channel__room__isnull=True, channel_id__in=joined_channel_ids)

        # Member-based discovery needs a shared membership, and room members
        # must not have been added automatically. DM members are unaffected.
        member_ids = Membership.objects.filter(channel_id__in=joined_channel_ids, volatile=False).filter(
            Q(channel__room__isnull=True)
            | Q(joined_by_force=False)
            | Q(joined_by_force__isnull=True, channel__room__in=legacy_member_room_ids)
        ).values("user_id")
        # Room-chat history can be read without joining it. Only real original,
        # non-deleted messages reveal their authors, not edits or member events.
        sender_ids = ChatEvent.objects.filter(
            sender_channels,
            channel__event=event,
            event_type="channel.message",
            replaces__isnull=True,
            sender__isnull=False,
        ).exclude(content__type="deleted").values("sender_id")
    return (Q(id__in=member_ids) | Q(id__in=sender_ids)) & ~Q(id=user.id)


def admin_user_search_q(search_term):
    """Admin-only user search; the queryset must be annotated with ``id_text``."""
    return (
        Q(token_id__icontains=search_term)
        | Q(email__icontains=search_term)
        | Q(profile__contact_email__icontains=search_term)
        | Q(wikimedia_username__icontains=search_term)
        | Q(id_text__istartswith=search_term)
    )


@database_sync_to_async
def list_users(
    event_id,
    page,
    page_size,
    search_term,
    search_fields=None,
    badge=None,
    trait_badges_map=None,
    include_banned=True,
    include_admin_info=False,
    include_private=False,
    requesting_user=None,
    event=None,
) -> object:
    qs = (
        User.objects.filter(
            event_id=event_id,
            deleted=False,
            type=User.UserType.PERSON,
        )
        .exclude(profile__display_name__isnull=True)
        .exclude(profile__display_name__exact="")
    )
    if not include_private:
        visible = Q(show_publicly=True)
        if requesting_user:
            visible |= _chat_contacts_q(requesting_user, event=event)
        qs = qs.filter(visible)
    if not include_banned:
        qs = qs.exclude(moderation_state=User.ModerationState.BANNED)
    if badge:
        conditions = []
        if trait_badges_map:
            for t_trait, t_badge in trait_badges_map.items():
                if t_badge == badge:
                    conditions.append(Q(traits__contains=[t_trait]))
        if conditions:
            qs = qs.filter(reduce(operator.or_, conditions))
        else:
            qs = qs.none()

    if search_term:
        conditions = [(Q(profile__display_name__icontains=search_term))]
        if not include_admin_info:
            # A plain exclude() also drops rows without the key, because the
            # JSON comparison is NULL for them.
            qs = qs.filter(
                Q(profile__video_public_visibility__isnull=True)
                | ~Q(profile__video_public_visibility=VISIBILITY_ANONYMOUS)
            )
        search_fields = search_fields or []
        for field in search_fields:
            conditions.append(
                Q(**{"profile__fields__" + field + "__icontains": search_term})
            )

        if include_admin_info:
            qs = qs.annotate(id_text=Cast('id', output_field=CharField()))
            conditions.append(admin_user_search_q(search_term))

            with scopes_disabled():
                matching_tokens = set(
                    OrderPosition.objects.filter(
                        Q(secret__icontains=search_term) | Q(order__code__icontains=search_term),
                        order__event_id=event_id,
                    ).values_list("pseudonymization_id", flat=True)
                )
            if matching_tokens:
                conditions.append(Q(token_id__in=[t for t in matching_tokens if t]))

        qs = qs.filter(reduce(operator.or_, conditions))

    try:
        value_fields = (
            "id",
            "profile",
            "traits",
            "last_login",
            "moderation_state",
            "token_id",
            "pretalx_id",
        )
        if include_admin_info:
            qs_values = qs.order_by("profile__display_name").values(
                *value_fields,
                "email",
                "wikimedia_username",
            )
        else:
            qs_values = qs.order_by("profile__display_name").values(*value_fields)
        p = Paginator(
            qs_values,
            page_size,
        ).page(page)
        admin_fields_by_id = (
            _resolve_admin_fields_for_users(event_id, p.object_list)
            if include_admin_info and p.object_list
            else {}
        )
        return {
            "results": sorted(
                (
                    dict(
                        id=str(u["id"]),
                        **public_identity_fields(
                            u["profile"],
                            u["id"],
                            u["pretalx_id"],
                            include_admin_info=include_admin_info,
                        ),
                        inactive=u["last_login"] is None
                        or u["last_login"] < now() - timedelta(hours=36),
                        badges=(
                            sorted(
                                list(
                                    {
                                        badge
                                        for trait, badge in trait_badges_map.items()
                                        if trait in u["traits"]
                                    }
                                )
                            )
                            if trait_badges_map
                            else []
                        ),
                        **(
                            admin_fields_by_id.get(u["id"], {})
                            if include_admin_info
                            else {}
                        ),
                    )
                    for u in p.object_list
                ),
                key=lambda u: (
                    u["profile"]["display_name"].lower(),
                    int(u["inactive"] or 0),
                ),
            ),
            "isLastPage": not p.has_next(),
        }
    except InvalidPage:
        return {
            "results": [],
            "isLastPage": True,
        }


USER_TABLE_PAGE_SIZES = (25, 50, 100)
USER_TABLE_DEFAULT_ORDER_BY = "last_active"
USER_TABLE_ORDER_FIELDS = {
    "id": F("id"),
    "name": Lower("name_text"),
    "organization": Lower("organization"),
    # No "email": rows can show a ticket or account email that is resolved
    # only after paging, so sorting by the stored email would misplace them.
    "last_active": F("last_login"),
    "moderation_state": F("moderation_state"),
}


def _buyer_email_spellings(event_id, emails):
    """Stored spellings of the given lowercased emails, as each one has its own hash token."""
    if not emails:
        return set()
    orders = Order.objects.filter(event_id=event_id, status=Order.STATUS_PAID)
    accounts = User.objects.filter(event__isnull=True)
    return {
        email
        for qs in (orders, accounts)
        for email in qs.annotate(lower_email=Lower("email"))
        .filter(lower_email__in=emails)
        .values_list("email", flat=True)
    }


def account_email_search_q(search_term):
    """Match users without a stored email by the platform account email their row shows.

    The queryset must be annotated with ``contact_email`` and ``token_upper``.
    """
    with scopes_disabled():
        account_emails = User.objects.filter(
            event__isnull=True, email__icontains=search_term
        ).values_list("email", flat=True)
        tokens = {token for email in account_emails for token in _order_email_hash_keys(email)}
    return Q(contact_email__isnull=True, token_upper__in=tokens)


def paid_ticket_search_q(event_id, search_term):
    """Match users by the code of a paid ticket, the same way the table finds their ticket.

    The queryset must be annotated with ``token_upper``: older rows may store a lowercase token.
    """
    with scopes_disabled():
        tickets = OrderPosition.objects.filter(
            Q(secret__icontains=search_term) | Q(order__code__icontains=search_term),
            order__event_id=event_id,
            order__status=Order.STATUS_PAID,
            addon_to__isnull=True,
            canceled=False,
        ).values_list("pseudonymization_id", "secret", "order__email")
        matches = list(tickets)
        # A buyer-email token shows only the buyer's latest paid ticket in the
        # table, so it may only match through that ticket.
        latest_by_email = latest_paid_ticket_rows_by_email(
            event_id, list({email for _, _, email in matches if email})
        )
        tokens = set()
        shown_buyers = set()
        for pseudonymization_id, secret, email in matches:
            if pseudonymization_id:
                tokens.add(pseudonymization_id.upper())
            buyer = (email or "").strip().lower()
            latest = latest_by_email.get(buyer)
            if latest and latest["ticket_code"] == secret:
                shown_buyers.add(buyer)
                tokens.update(_order_email_hash_keys(email))
        for email in _buyer_email_spellings(event_id, shown_buyers):
            tokens.update(_order_email_hash_keys(email))
        # Older users have only the hash of their buyer email as token; the table
        # shows that email, so searching for it has to find them too.
        buyer_emails = (
            Order.objects.filter(
                event_id=event_id,
                status=Order.STATUS_PAID,
                email__icontains=search_term,
            )
            .values_list("email", flat=True)
            .distinct()
        )
        for email in buyer_emails:
            tokens.update(_order_email_hash_keys(email))
    return Q(token_upper__in=tokens)


class UserTableResult(TypedDict):
    results: list[dict[str, Any]]
    total: int
    page: int
    total_pages: int
    page_size: int


def profile_text(*path):
    """Text value at ``path`` in ``User.profile``, with blank strings as NULL."""
    *parents, key = path
    source = "profile"
    for parent in parents:
        source = KeyTransform(parent, source)
    return NullIf(KeyTextTransform(key, source), Value("", output_field=TextField()))


def stored_contact_email():
    """The email a row shows before ticket and account fallbacks, or NULL.

    Follows ``video_contact_email_from_profile``: the profile value counts only
    when it is text, and blank values fall through to ``User.email``.
    """
    blank = Value("", output_field=TextField())
    is_text = Exact(
        Func(KeyTransform("contact_email", "profile"), function="jsonb_typeof", output_field=TextField()),
        "string",
    )
    from_profile = Case(
        When(is_text, then=Trim(KeyTextTransform("contact_email", "profile"))),
        output_field=TextField(),
    )
    return Coalesce(
        NullIf(from_profile, blank),
        NullIf(Trim(Cast("email", TextField())), blank),
    )


@database_sync_to_async
def list_users_table(
    event_id,
    page=1,
    page_size=USER_TABLE_PAGE_SIZES[0],
    search="",
    order_by=USER_TABLE_DEFAULT_ORDER_BY,
    order="desc",
    trait_badges_map=None,
    include_banned=False,
    include_private=False,
) -> UserTableResult:
    """One page of the organizer users table, including users without a display name."""
    if page_size not in USER_TABLE_PAGE_SIZES:
        page_size = USER_TABLE_PAGE_SIZES[0]
    if not isinstance(order_by, str) or order_by not in USER_TABLE_ORDER_FIELDS:
        order_by = USER_TABLE_DEFAULT_ORDER_BY

    qs = User.objects.filter(
        event_id=event_id,
        deleted=False,
        type=User.UserType.PERSON,
    ).annotate(
        name_text=profile_text("display_name"),
        organization=profile_text("fields", "company"),
        contact_email=Lower(stored_contact_email()),
    )
    if not include_private:
        qs = qs.filter(show_publicly=True)
    if not include_banned:
        qs = qs.exclude(moderation_state=User.ModerationState.BANNED)

    if search:
        qs = qs.annotate(
            id_text=Cast("id", output_field=CharField()),
            token_upper=Upper("token_id"),
        ).filter(
            Q(name_text__icontains=search)
            | Q(organization__icontains=search)
            | admin_user_search_q(search)
            | paid_ticket_search_q(event_id, search)
            | account_email_search_q(search)
        )

    ordering = USER_TABLE_ORDER_FIELDS[order_by]
    if order == "asc":
        qs = qs.order_by(ordering.asc(nulls_last=True), "id")
    else:
        qs = qs.order_by(ordering.desc(nulls_last=True), "-id")

    paginator = Paginator(
        qs.values(
            "id",
            "profile",
            "traits",
            "last_login",
            "moderation_state",
            "token_id",
            "email",
            "wikimedia_username",
            "organization",
        ),
        page_size,
    )
    # Pages past the end fall back to the last page, e.g. after users were deleted.
    current = paginator.get_page(page)
    rows = list(current.object_list)
    for row in rows:
        # A signed token can create a user whose profile is not an object.
        if not isinstance(row["profile"], dict):
            row["profile"] = {}
    admin_fields_by_id = _resolve_admin_fields_for_users(event_id, rows)
    return {
        "results": [
            {
                "id": str(u["id"]),
                "profile": public_profile(u["profile"]) or {},
                "organization": u["organization"],
                "last_login": u["last_login"].isoformat() if u["last_login"] else None,
                "badges": sorted(
                    {
                        badge
                        for trait, badge in (trait_badges_map or {}).items()
                        if trait in (u["traits"] or [])
                    }
                ),
                **admin_fields_by_id[u["id"]],
            }
            for u in rows
        ],
        "total": paginator.count,
        "page": current.number,
        "total_pages": paginator.num_pages,
        "page_size": page_size,
    }


async def user_broadcast(event_type, data, user_id, socket_id):
    await get_channel_layer().group_send(
        GROUP_USER.format(id=user_id),
        {
            "type": "user.broadcast",
            "event_type": event_type,
            "data": data,
            "socket": socket_id,
        },
    )
