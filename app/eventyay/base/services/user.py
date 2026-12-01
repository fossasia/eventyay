import logging
import operator
from collections import namedtuple
from datetime import timedelta
from functools import reduce

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from django.core.cache import cache
from django.core.paginator import InvalidPage, Paginator
from django.db.models import CharField, Exists, OuterRef, Q
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast, Lower
from django.db.transaction import atomic
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled
from redis.exceptions import RedisError

from eventyay.base.models import AuditLog, Event
from eventyay.base.models.auth import PRIVATE_PROFILE_KEYS, User, public_profile
from eventyay.base.models.event import EventView
from eventyay.base.models.orders import Order, OrderPosition
from eventyay.base.models.room import AnonymousInvite, RoomView
from eventyay.base.operational_logging import OUTCOME_FAILURE, is_safe_identifier, log_event
from eventyay.common.templatetags.event_tags import short_user_label
from eventyay.core.permissions import Permission
from eventyay.eventyay_common.utils import encode_email
from eventyay.features.live.channels import GROUP_ROOM_VIEWERS, GROUP_USER
from eventyay.features.live.exceptions import ConsumerException

_WIKI_PROFILE_FIELD_KEYS = (
    "wikimedia_username",
    "wikimania_username",
    "wiki_username",
)

logger = logging.getLogger(__name__)

# Non-empty sentinel: Redis cache may not round-trip empty strings reliably.
_EMAIL_HASH_CACHE_MISS = "-"
_EMAIL_HASH_CACHE_TTL = 1800
# Negative account lookups use a shorter TTL and cache.add so a concurrent
# account create can overwrite (or block) a stale miss.
_ACCOUNT_HASH_MISS_TTL = 60


def display_wikimedia_username_from_profile(profile, stored_username):
    if stored_username:
        return stored_username
    fields = (profile or {}).get("fields") or {}
    for key in _WIKI_PROFILE_FIELD_KEYS:
        val = fields.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def is_organizer_token_id(token_id):
    normalized = (token_id or "").strip().lower()
    return normalized.endswith(":orga")


def strip_organizer_token_suffix(token_id):
    normalized = (token_id or "").strip()
    if normalized.lower().endswith(":orga"):
        return normalized[:-5]
    return normalized


def _base_hash_token(token_id):
    base = strip_organizer_token_suffix(token_id)
    if not base or len(base) != 7:
        return ""
    if all(c in "0123456789ABCDEFabcdef" for c in base):
        return base
    return ""


def _is_email_hash_uid_token(token_id):
    return bool(_base_hash_token(token_id))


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
    normalized_email = (email or '').strip().lower()
    payload = {
        'email': email,
        'wikimedia_username': (wikimedia_username or '').strip(),
    }
    for h in _order_email_hash_keys(email):
        key = _account_hash_cache_key(h)
        existing = cache.get(key)
        if isinstance(existing, dict) and (
            existing.get('ambiguous')
            or (existing.get('email') or '').strip().lower() not in ('', normalized_email)
        ):
            cache.set(
                key,
                {**existing, 'ambiguous': True},
                _EMAIL_HASH_CACHE_TTL,
            )
            continue
        cache.set(key, payload, _EMAIL_HASH_CACHE_TTL)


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
    """Refresh current account fields for an email while preserving ambiguity markers."""
    normalized = (email or '').strip()
    if not normalized:
        return
    _cache_account_hash_hits(normalized, wikimedia_username)


def _unresolved_hash_tokens(token_ids, ticket_by_token):
    return [
        t
        for t in token_ids
        if t and _is_email_hash_uid_token(t) and not _ticket_lookup(ticket_by_token, t)
    ]


def _safe_str(value):
    return value if isinstance(value, str) else ""


def video_contact_email_from_profile(profile):
    return _safe_str((profile or {}).get("contact_email") if isinstance(profile, dict) else "").strip()


def video_display_name_from_profile(profile):
    return _safe_str((profile or {}).get("display_name") if isinstance(profile, dict) else "").strip()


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
    if account.get("ambiguous"):
        account = {}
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
    """Map video JWT uid (email hash, with optional :orga suffix) to account email and Wikimedia username.

    Uses a short-TTL cache keyed by email hash so hot paths (Video auth /
    websocket connect) avoid a full platform-user table scan on every call.
    Entries are invalidated when a platform account email/username changes.
    """
    hash_pairs = [(t, _base_hash_token(t)) for t in token_ids if t and _base_hash_token(t)]
    if not hash_pairs:
        return {}
    wanted = {base.upper() for _, base in hash_pairs}
    result = {}
    uncached = set()
    for h in wanted:
        val = cache.get(_account_hash_cache_key(h))
        if val is None:
            uncached.add(h)
        elif val and val != _EMAIL_HASH_CACHE_MISS:
            result[h] = val

    if uncached:
        seen_emails_by_hash = {}
        ambiguous_hashes = set()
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
                email_lower = email.lower()
                email_hashes = _order_email_hash_keys(email)
                matched_hashes = [h for h in email_hashes if h in uncached]
                if not matched_hashes:
                    continue
                payload = {
                    "email": email,
                    "wikimedia_username": (
                        row.get("wikimedia_username") or ""
                    ).strip(),
                }
                for h in matched_hashes:
                    prev_email = seen_emails_by_hash.get(h)
                    if prev_email is not None and prev_email != email_lower:
                        ambiguous_hashes.add(h)
                        if h in result:
                            result[h] = {**result[h], "ambiguous": True}
                        continue
                    seen_emails_by_hash[h] = email_lower
                    if h not in result:
                        result[h] = payload
        for h in list(result):
            if h in uncached:
                entry = result[h]
                if h in ambiguous_hashes:
                    entry = {**entry, "ambiguous": True}
                    result[h] = entry
                cache.set(_account_hash_cache_key(h), entry, _EMAIL_HASH_CACHE_TTL)
        remaining_misses = uncached - set(seen_emails_by_hash)
        # Use add() so a concurrent account create/write-through wins over this miss.
        _add_hash_cache_misses(
            _account_hash_cache_key(h) for h in remaining_misses
        )

    return {
        token: result[base.upper()]
        for token, base in hash_pairs
        if base.upper() in result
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

    base_hash = _base_hash_token(normalized_token)
    if base_hash:
        accounts = resolve_account_fields_by_token_ids([base_hash])
        for key, account in accounts.items():
            if key.upper() == base_hash.upper():
                if account.get("ambiguous"):
                    continue
                email = (account.get("email") or "").strip()
                if email:
                    return email.lower()
    return None


def _resolve_unique_platform_user_by_email(email):
    normalized = (email or "").strip()
    if not normalized:
        return None
    with scopes_disabled():
        matches = list(
            User.objects.filter(event__isnull=True, email__iexact=normalized)
            .order_by("id")[:2]
        )
    if len(matches) != 1:
        return None
    return matches[0]


def resolve_platform_user_by_token_id(token_id):
    """Return the unique platform-level User (event=None) matching an email-hash token_id."""
    base_hash = _base_hash_token(token_id)
    if not base_hash:
        return None
    accounts = resolve_account_fields_by_token_ids([base_hash])
    account = _ticket_lookup(accounts, base_hash)
    if not account or account.get("ambiguous"):
        return None
    return _resolve_unique_platform_user_by_email(account.get("email"))


def resolve_platform_user_for_video_user(video_user, *, require_verified_link=True):
    """Return the linked platform User for an event-scoped person User, or None."""
    if not isinstance(video_user, User) or not video_user.pk or not video_user.event_id:
        return None
    if video_user.type != User.UserType.PERSON:
        return None
    profile = video_user.profile if isinstance(video_user.profile, dict) else {}
    if require_verified_link and not profile.get("_platform_linked"):
        return None
    stored_email = video_contact_email_from_profile(profile)
    if stored_email:
        platform_user = _resolve_unique_platform_user_by_email(stored_email)
        if platform_user:
            return platform_user
    return resolve_platform_user_by_token_id(video_user.token_id)


def get_account_label_for_video_user(video_user) -> str:
    """Return the short account label for a video user backed by a platform account."""
    platform_user = resolve_platform_user_for_video_user(video_user)
    if not platform_user:
        return ""
    return short_user_label(platform_user)


def _safe_hashes_for_platform_user(platform_user):
    email = (platform_user.email or "").strip()
    if not email:
        return ()
    hashes = _order_email_hash_keys(email)
    if not hashes:
        return ()
    accounts = resolve_account_fields_by_token_ids(hashes)
    expected = email.lower()
    safe = []
    for h in hashes:
        account = _ticket_lookup(accounts, h)
        if (
            account
            and not account.get("ambiguous")
            and (account.get("email") or "").strip().lower() == expected
        ):
            safe.append(h)
    return tuple(safe)


def linked_video_users_qs(platform_user):
    """Return an indexed queryset of non-deleted event-scoped person users linked to ``platform_user``."""
    if not isinstance(platform_user, User) or platform_user.event_id is not None:
        return User.objects.none()
    safe_hashes = _safe_hashes_for_platform_user(platform_user)
    if not safe_hashes:
        return User.objects.none()
    token_candidates = []
    for h in safe_hashes:
        upper_h = h.upper()
        lower_h = h.lower()
        bases = (upper_h, lower_h) if upper_h != lower_h else (upper_h,)
        for base in bases:
            token_candidates.extend((base, f"{base}:orga", f"{base}:ORGA"))
    normalized_email = (platform_user.email or "").strip()
    return User.objects.filter(
        event__isnull=False,
        deleted=False,
        type=User.UserType.PERSON,
        token_id__in=token_candidates,
    ).filter(
        Q(profile__contact_email__isnull=True)
        | Q(profile__contact_email="")
        | Q(profile__contact_email__iexact=normalized_email)
    )


def _iter_event_scoped_siblings(platform_user, *, exclude_user_id=None, lock=False):
    """Yield ``(event, queryset_list)`` pairs with ``scope(event=event)`` active."""
    if not isinstance(platform_user, User) or platform_user.event_id is not None:
        return
    with scopes_disabled():
        base_qs = linked_video_users_qs(platform_user)
        if exclude_user_id is not None:
            base_qs = base_qs.exclude(pk=exclude_user_id)
        pairs = set(base_qs.values_list("event_id", "id"))
        normalized_email = (platform_user.email or "").strip()
        if normalized_email:
            pseudonym_qs = User.objects.filter(
                event__isnull=False,
                deleted=False,
                type=User.UserType.PERSON,
                profile___platform_linked=True,
                profile__contact_email__iexact=normalized_email,
            )
            if exclude_user_id is not None:
                pseudonym_qs = pseudonym_qs.exclude(pk=exclude_user_id)
            pairs.update(pseudonym_qs.values_list("event_id", "id"))
    if not pairs:
        return
    ids_by_event = {}
    for event_id, user_id in sorted(pairs, key=lambda item: (item[0], str(item[1]))):
        ids_by_event.setdefault(event_id, []).append(user_id)
    events = Event.objects.in_bulk(ids_by_event.keys())
    for event_id, user_ids in ids_by_event.items():
        event = events.get(event_id)
        if event is None:
            continue
        with scope(event=event):
            qs = User.objects.filter(pk__in=user_ids, event=event).order_by("id")
            if lock:
                qs = qs.select_for_update()
            yield event, list(qs)


def _merge_public_into_event_profile(existing_profile, canonical_public):
    if isinstance(existing_profile, dict) and isinstance(existing_profile.get("_moderated_profile"), dict):
        merged = dict(public_profile(existing_profile["_moderated_profile"]))
    else:
        merged = dict(canonical_public) if isinstance(canonical_public, dict) else {}
    if isinstance(existing_profile, dict):
        for key in PRIVATE_PROFILE_KEYS:
            if key in existing_profile:
                merged[key] = existing_profile[key]
    return merged


def _has_meaningful_public_profile(profile):
    if not isinstance(profile, dict):
        return False
    cleaned = public_profile(profile)
    return any(
        bool(value.strip()) if isinstance(value, str) else bool(value)
        for value in cleaned.values()
    )


def _is_unmoderated_meaningful_profile(profile):
    return (
        isinstance(profile, dict)
        and not isinstance(profile.get("_moderated_profile"), dict)
        and _has_meaningful_public_profile(profile)
    )


def _resolve_canonical_platform_profile(platform_user, *, fallback_profile=None, current_video_user=None):
    """Return the account-level public profile dict for ``platform_user``, seeding if needed."""
    raw_platform_profile = platform_user.profile if isinstance(platform_user.profile, dict) else {}
    platform_profile = public_profile(raw_platform_profile)
    if _has_meaningful_public_profile(platform_profile):
        return platform_profile
    if raw_platform_profile.get("_profile_initialized"):
        return platform_profile

    seed = None
    current_is_orga = is_organizer_token_id(getattr(current_video_user, "token_id", None))
    if (
        current_video_user is not None
        and not current_is_orga
        and _is_unmoderated_meaningful_profile(getattr(current_video_user, "profile", None))
    ):
        seed = public_profile(current_video_user.profile)
    else:
        existing_rows = []
        for _ev, users in _iter_event_scoped_siblings(platform_user):
            for u in users:
                existing_rows.append((u.last_login, str(u.id), u.token_id, u.profile))
        existing_rows.sort(
            key=lambda item: (item[0] is not None, item[0] or now(), item[1]),
            reverse=True,
        )
        # Prefer attendee/public unmoderated profile over :orga if both pre-exist before unification.
        public_row = next(
            (
                profile
                for _ll, _uid, tid, profile in existing_rows
                if not is_organizer_token_id(tid) and _is_unmoderated_meaningful_profile(profile)
            ),
            None,
        )
        if public_row is not None:
            seed = public_profile(public_row)
        elif (
            current_video_user is not None
            and _is_unmoderated_meaningful_profile(getattr(current_video_user, "profile", None))
        ):
            seed = public_profile(current_video_user.profile)
        else:
            any_row = next(
                (profile for _ll, _uid, _tid, profile in existing_rows if _is_unmoderated_meaningful_profile(profile)),
                None,
            )
            if any_row is not None:
                seed = public_profile(any_row)

    if not seed and isinstance(fallback_profile, dict):
        cleaned_fallback = public_profile(fallback_profile)
        if _has_meaningful_public_profile(cleaned_fallback):
            seed = cleaned_fallback

    if seed:
        non_empty_platform = {
            key: value
            for key, value in platform_profile.items()
            if (bool(value.strip()) if isinstance(value, str) else bool(value))
        }
        merged_public = {**seed, **non_empty_platform}
        stored_platform = {**merged_public, "_profile_initialized": True}
        if stored_platform != raw_platform_profile:
            platform_user.profile = stored_platform
            platform_user.save(update_fields=["profile"])
        return merged_public

    return platform_profile


def sync_platform_profile_to_video_user(
    video_user,
    platform_user,
    *,
    fallback_profile=None,
    mark_platform_linked=False,
):
    """Align ``video_user`` public profile and visibility with ``platform_user``."""
    canonical_public = _resolve_canonical_platform_profile(
        platform_user,
        fallback_profile=fallback_profile,
        current_video_user=video_user,
    )
    target_profile = _merge_public_into_event_profile(video_user.profile, canonical_public)
    if mark_platform_linked:
        target_profile["_platform_linked"] = True
    target_show_publicly = bool(platform_user.show_publicly)
    save_fields = []
    if target_profile != (video_user.profile if isinstance(video_user.profile, dict) else {}):
        video_user.profile = target_profile
        save_fields.append("profile")
    if bool(video_user.show_publicly) != target_show_publicly:
        video_user.show_publicly = target_show_publicly
        save_fields.append("show_publicly")
    if save_fields:
        video_user.save(update_fields=save_fields)
    return video_user


def sync_platform_profile_to_linked_video_users(platform_user, *, exclude_user_id=None):
    """Propagate ``platform_user.profile`` and ``show_publicly`` to linked event-scoped users."""
    if not isinstance(platform_user, User) or not platform_user.pk or platform_user.event_id is not None:
        return []
    canonical_public = public_profile(platform_user.profile) if isinstance(platform_user.profile, dict) else {}
    target_show_publicly = bool(platform_user.show_publicly)
    updated_users = []
    for _ev, siblings in _iter_event_scoped_siblings(platform_user, exclude_user_id=exclude_user_id, lock=True):
        for sibling in siblings:
            target_profile = _merge_public_into_event_profile(sibling.profile, canonical_public)
            save_fields = []
            if target_profile != (sibling.profile if isinstance(sibling.profile, dict) else {}):
                sibling.profile = target_profile
                save_fields.append("profile")
            if bool(sibling.show_publicly) != target_show_publicly:
                sibling.show_publicly = target_show_publicly
                save_fields.append("show_publicly")
            if save_fields:
                sibling.save(update_fields=save_fields)
                updated_users.append(sibling)
    return updated_users


@atomic
def sync_platform_show_publicly_to_video_users(platform_user, *, exclude_user_id=None):
    """Lock ``platform_user`` and propagate ``platform_user.show_publicly`` to linked video users."""
    if not isinstance(platform_user, User) or not platform_user.pk or platform_user.event_id is not None:
        return 0
    locked_platform = User.objects.select_for_update().get(pk=platform_user.pk, event__isnull=True)
    target_show_publicly = bool(locked_platform.show_publicly)
    updated_count = 0
    for _ev, siblings in _iter_event_scoped_siblings(
        locked_platform, exclude_user_id=exclude_user_id, lock=True
    ):
        for sibling in siblings:
            if bool(sibling.show_publicly) != target_show_publicly:
                sibling.show_publicly = target_show_publicly
                sibling.save(update_fields=["show_publicly"])
                updated_count += 1
    return updated_count


def _record_and_update_visibility_target(event, scoped_user, show_publicly, *, is_origin, targets, handled_user_ids):
    handled_user_ids.add(scoped_user.pk)
    was_public = bool(scoped_user.show_publicly)
    if was_public != show_publicly:
        scoped_user.show_publicly = show_publicly
        scoped_user.save(update_fields=["show_publicly"])
    needs_viewer_sync = True
    active_room_ids = list(
        RoomView.objects.filter(user=scoped_user, end__isnull=True)
        .values_list("room_id", flat=True)
        .distinct()
    )
    serialized_public = None
    if show_publicly and active_room_ids:
        trait_badges_map = (getattr(event, "config", None) or {}).get("trait_badges_map")
        serialized_public = scoped_user.serialize_public(trait_badges_map=trait_badges_map)
    targets.append({
        "user_id": scoped_user.pk,
        "event_id": scoped_user.event_id,
        "is_origin": is_origin,
        "was_public": was_public,
        "needs_viewer_sync": needs_viewer_sync,
        "active_room_ids": active_room_ids,
        "serialized_public": serialized_public,
    })


@atomic
def set_visibility_for_platform_or_video_user(
    *,
    video_user=None,
    platform_user=None,
    show_publicly: bool,
    allow_platform_sync: bool = True,
):
    """Atomically update ``show_publicly`` on the platform account and all linked event users.

    Locks the shared platform user before any event-scoped rows to avoid lock-order deadlocks.
    Returns broadcast metadata covering active room viewers and linked sessions across all events.
    """
    resolved_platform = platform_user
    if resolved_platform is None and video_user is not None and allow_platform_sync:
        resolved_platform = resolve_platform_user_for_video_user(video_user)

    locked_platform = None
    if resolved_platform is not None and resolved_platform.pk:
        locked_platform = User.objects.select_for_update().get(
            pk=resolved_platform.pk,
            event__isnull=True,
        )
        if bool(locked_platform.show_publicly) != show_publicly:
            locked_platform.show_publicly = show_publicly
            locked_platform.save(update_fields=["show_publicly"])

    targets = []
    handled_user_ids = set()

    locked_origin = None
    if video_user is not None and video_user.pk:
        origin_event = video_user.event
        with scope(event=origin_event):
            locked_origin = User.objects.select_for_update().get(pk=video_user.pk, event=origin_event)
            _record_and_update_visibility_target(
                origin_event,
                locked_origin,
                show_publicly,
                is_origin=True,
                targets=targets,
                handled_user_ids=handled_user_ids,
            )

    if locked_platform is not None:
        exclude_id = locked_origin.pk if locked_origin is not None else None
        for ev, siblings in _iter_event_scoped_siblings(
            locked_platform, exclude_user_id=exclude_id, lock=True
        ):
            for sibling in siblings:
                if sibling.pk not in handled_user_ids:
                    _record_and_update_visibility_target(
                        ev,
                        sibling,
                        show_publicly,
                        is_origin=False,
                        targets=targets,
                        handled_user_ids=handled_user_ids,
                    )

    sync_version = (
        locked_platform.version
        if locked_platform is not None
        else (locked_origin.version if locked_origin is not None else 0)
    )
    return {
        "show_publicly": show_publicly,
        "sync_version": sync_version,
        "targets": targets,
        "origin_user": locked_origin,
        "platform_user": locked_platform,
    }


async def broadcast_visibility_change(summary, *, exclude_socket_id=None, channel_layer=None):
    """Broadcast room viewer presence and ``user.updated`` events across all affected events."""
    layer = channel_layer or get_channel_layer()
    show_publicly = bool(summary["show_publicly"])
    sync_version = summary.get("sync_version", 0)
    for target in summary.get("targets", ()):
        if target.get("needs_viewer_sync") and layer is not None:
            for room_id in target["active_room_ids"]:
                group_name = GROUP_ROOM_VIEWERS.format(id=room_id)
                if show_publicly:
                    await layer.group_send(
                        group_name,
                        {
                            "type": "room.viewer.added",
                            "user": target["serialized_public"],
                            "_show_publicly": True,
                            "_room": str(room_id),
                        },
                    )
                else:
                    await layer.group_send(
                        group_name,
                        {
                            "type": "room.viewer.removed",
                            "user_id": str(target["user_id"]),
                            "_show_publicly": False,
                            "_visibility_changed": True,
                            "_room": str(room_id),
                        },
                    )
        await user_broadcast(
            "user.updated",
            {"show_publicly": show_publicly, "_visibility_version": sync_version},
            target["user_id"],
            exclude_socket_id,
        )


def broadcast_visibility_change_sync(summary, *, exclude_socket_id=None):
    """Synchronous wrapper for ``broadcast_visibility_change`` (best-effort)."""
    if not summary.get("targets"):
        return
    try:
        async_to_sync(broadcast_visibility_change)(summary, exclude_socket_id=exclude_socket_id)
    except (RedisError, OSError, TimeoutError, RuntimeError):
        logger.exception(
            "Failed to broadcast visibility change for %s",
            [t["user_id"] for t in summary.get("targets", ())],
        )


def _refresh_verified_contact_email(video_user, event_id, token_id, platform_user):
    """Refresh ``contact_email`` while keeping the row bound to ``platform_user``."""
    verified_email = (platform_user.email or "").strip().lower()
    effective_email = verified_email
    if token_id:
        refreshed_email = resolve_video_jwt_contact_email(event_id, token_id)
        if refreshed_email and refreshed_email != verified_email:
            other = _resolve_unique_platform_user_by_email(refreshed_email)
            if other is None or other.pk == platform_user.pk:
                effective_email = refreshed_email
    if not effective_email:
        return
    profile_copy = dict(video_user.profile or {})
    if profile_copy.get("contact_email") != effective_email:
        profile_copy["contact_email"] = effective_email
        video_user.profile = profile_copy
        video_user.save(update_fields=["profile"])


def apply_video_jwt_contact_to_profile(user, event_id, token_id):
    """Store resolved contact email on an event-scoped user's profile (not User.email)."""
    contact_email = resolve_video_jwt_contact_email(event_id, token_id)
    if not contact_email:
        return
    profile = dict(user.profile or {})
    if profile.get("contact_email") == contact_email:
        return
    profile["contact_email"] = contact_email
    user.profile = profile
    user.save(update_fields=["profile"])


def _latest_paid_ticket_row_for_email(event_id, email):
    """Return the latest paid ticket row for an order email on this event."""
    normalized = (email or "").strip()
    if not normalized:
        return None
    with scopes_disabled():
        pos = (
            OrderPosition.objects.filter(
                order__event_id=event_id,
                order__email__iexact=normalized,
                order__status=Order.STATUS_PAID,
                addon_to__isnull=True,
                canceled=False,
            )
            .select_related("order")
            .order_by("-order__datetime", "positionid")
            .first()
        )
    if not pos:
        return None
    return _make_ticket_row(pos.order.code, pos.secret, pos.order.email)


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
        (t, _base_hash_token(t))
        for t in uniq
        if not _ticket_lookup(result, t) and _base_hash_token(t)
    ]
    if need_hash:
        need_hash_upper = {base.upper() for _, base in need_hash}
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
            hash_to_email[base.upper()]
            for _, base in need_hash
            if base.upper() in hash_to_email
        ]
        emails = list(dict.fromkeys(resolved))
        positions_by_email = {}
        if emails:
            email_conditions = reduce(
                operator.or_, (Q(order__email__iexact=e) for e in emails), Q()
            )
            with scopes_disabled():
                rows = (
                    OrderPosition.objects.filter(
                        email_conditions,
                        order__event_id=event_id,
                        order__status=Order.STATUS_PAID,
                        addon_to__isnull=True,
                        canceled=False,
                    )
                    .select_related("order")
                    .order_by("order__email", "-order__datetime", "positionid")
                )
                for pos in rows:
                    key = (pos.order.email or "").strip().lower()
                    if key and key not in positions_by_email:
                        positions_by_email[key] = _make_ticket_row(
                            pos.order.code, pos.secret, pos.order.email
                        )
        for orig, base in need_hash:
            email = hash_to_email.get(base.upper())
            if not email:
                continue
            row = positions_by_email.get(email.strip().lower())
            if row:
                result[orig] = dict(row)
    return result


def build_admin_ticket_lookups(event_id, token_ids):
    """Return ticket and account lookup maps for admin user list fields."""
    uniq = list(dict.fromkeys(t for t in token_ids if t))
    ticket_by_token = build_admin_ticket_rows_by_token(event_id, uniq)
    unresolved = _unresolved_hash_tokens(uniq, ticket_by_token)
    account_by_token = (
        resolve_account_fields_by_token_ids(unresolved) if unresolved else {}
    )
    for token in unresolved:
        email = (_ticket_lookup(account_by_token, token).get("email") or "").strip()
        if not email:
            continue
        row = _latest_paid_ticket_row_for_email(event_id, email)
        if row:
            ticket_by_token[token] = row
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
            profile=public_profile(u["profile"]),
            pretalx_id=u["pretalx_id"],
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


def _resolve_platform_user_for_token_login(event_id, token_id, *, existing_user=None):
    """Resolve the unique platform User for a video JWT without scanning platform accounts for ticket buyers."""
    if existing_user is not None:
        stored_email = video_contact_email_from_profile(existing_user.profile)
        if stored_email:
            return _resolve_unique_platform_user_by_email(stored_email), stored_email
    ticket_rows = build_admin_ticket_rows_by_token(event_id, [token_id])
    ticket = _ticket_lookup(ticket_rows, token_id)
    ticket_email = (ticket.get("contact_email") or "").strip().lower()
    if ticket_email:
        return _resolve_unique_platform_user_by_email(ticket_email), ticket_email
    return resolve_platform_user_by_token_id(token_id), None


def get_user(
    event=None,
    *,
    with_id=None,
    with_token=None,
    with_client_id=None,
    with_invite_token=None,
    with_platform_user=None,
    with_session_user=None,
    with_session_key=None,
    is_organizer=False,
):
    if with_id:
        user = get_user_by_id(event.id, with_id)
        return user

    token_id = None
    anonymous_invite = None
    token_traits = None
    platform_user = None
    if with_platform_user:
        from eventyay.eventyay_common.video.traits_sync import (
            apply_live_team_video_traits,
            is_platform_event_admin,
        )
        from eventyay.eventyay_common.video.permissions import video_attendee_trait
        from eventyay.eventyay_common.utils import encode_email

        platform_user = with_platform_user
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

        if isinstance(with_platform_user, User) and with_platform_user.pk:
            with atomic():
                locked_platform = User.objects.select_for_update().get(
                    pk=with_platform_user.pk,
                    event__isnull=True,
                )
                user = get_user_by_token_id(event.id, token_id)
                if not user:
                    fallback_profile = {
                        'display_name': locked_platform.fullname or locked_platform.email.split('@')[0],
                    }
                    canonical_public = _resolve_canonical_platform_profile(
                        locked_platform,
                        fallback_profile=fallback_profile,
                    )
                    initial_profile = _merge_public_into_event_profile(
                        {
                            'contact_email': locked_platform.email,
                            '_platform_linked': True,
                        },
                        canonical_public,
                    )
                    return create_user(
                        event_id=event.id,
                        token_id=token_id,
                        traits=token_traits,
                        profile=initial_profile,
                        show_publicly=bool(locked_platform.show_publicly),
                    )
                platform_user = locked_platform
                if set(user.traits or []) != set(token_traits or []):
                    update_user(event.id, id=user.id, traits=token_traits, serialize=False)
                    user = get_user_by_id(event.id, user.id)
                _refresh_verified_contact_email(user, event.id, token_id, locked_platform)
                sync_platform_profile_to_video_user(
                    user,
                    locked_platform,
                    mark_platform_linked=True,
                )
                return user

        user = get_user_by_token_id(event.id, token_id)
        if not user:
            fallback_profile = {
                'display_name': with_platform_user.fullname or with_platform_user.email.split('@')[0],
            }
            initial_profile = {
                **fallback_profile,
                'contact_email': with_platform_user.email,
                '_platform_linked': True,
            }
            user = create_user(
                event_id=event.id,
                token_id=token_id,
                traits=token_traits,
                profile=initial_profile,
                show_publicly=None,
            )
            return user
    elif with_token:
        from eventyay.eventyay_common.video.traits_sync import apply_live_team_video_traits
        from eventyay.eventyay_common.video.permissions import video_attendee_trait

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
            token_traits = [
                t for t in raw_traits
                if t != 'admin'
                and not (isinstance(t, str) and (t.endswith('-organizer') or t.endswith('-moderator') or t.endswith('-video-moderator')))
            ]
            attendee_trait = video_attendee_trait(event.slug)
            if 'attendee' not in token_traits:
                token_traits.append('attendee')
            if attendee_trait not in token_traits:
                token_traits.append(attendee_trait)
        user = get_user_by_token_id(event.id, token_id)
        candidate_platform, _resolved_ticket_email = _resolve_platform_user_for_token_login(
            event.id,
            token_id,
            existing_user=user,
        )
        # Require authenticated session ownership matching the resolved account before linking.
        if (
            candidate_platform is not None
            and with_session_user is not None
            and getattr(with_session_user, "is_authenticated", False)
            and candidate_platform.pk == getattr(with_session_user, "pk", None)
        ):
            platform_user = candidate_platform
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
            if isinstance(user, User) and isinstance(platform_user, User) and platform_user.pk:
                fallback = with_token.get("profile") if with_token else None
                with atomic():
                    locked_platform = User.objects.select_for_update().get(
                        pk=platform_user.pk,
                        event__isnull=True,
                    )
                    _refresh_verified_contact_email(user, event.id, token_id, locked_platform)
                    sync_platform_profile_to_video_user(
                        user,
                        locked_platform,
                        fallback_profile=fallback,
                        mark_platform_linked=True,
                    )
            elif token_id:
                apply_video_jwt_contact_to_profile(user, event.id, token_id)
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
        if isinstance(platform_user, User) and platform_user.pk:
            with atomic():
                locked_platform = User.objects.select_for_update().get(
                    pk=platform_user.pk,
                    event__isnull=True,
                )
                canonical_public = _resolve_canonical_platform_profile(
                    locked_platform,
                    fallback_profile=profile,
                )
                merged_profile = {
                    **canonical_public,
                    "_platform_linked": True,
                }
                if contact_email:
                    merged_profile["contact_email"] = contact_email
                return create_user(
                    event_id=event.id,
                    token_id=token_id,
                    profile=merged_profile,
                    traits=traits,
                    pretalx_id=with_token.get("pretalx_id") if with_token else None,
                    show_publicly=bool(locked_platform.show_publicly),
                )
        server_managed_only = PRIVATE_PROFILE_KEYS - {"contact_email"}
        profile = (
            {
                key: value
                for key, value in profile.items()
                if key not in server_managed_only
            }
            if isinstance(profile, dict)
            else profile
        )
        if contact_email:
            profile = dict(profile or {})
            profile["contact_email"] = contact_email
        user = create_user(
            event_id=event.id,
            token_id=token_id,
            profile=profile,
            traits=traits,
            pretalx_id=with_token.get("pretalx_id") if with_token else None,
            show_publicly=None,
        )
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
    show_publicly=None,
):
    kwargs = {}
    if show_publicly is not None:
        kwargs["show_publicly"] = bool(show_publicly)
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
    allow_platform_sync=True,
    return_sync_info=False,
):
    # Lock the shared platform user before the event row to preserve global lock order.
    locked_platform = None
    if not is_admin and allow_platform_sync and isinstance(data, dict) and "profile" in data:
        lookup = (
            User.objects.filter(id=id, event_id=event_id)
            .values("type", "token_id", "profile")
            .first()
        )
        if lookup and lookup["type"] == User.UserType.PERSON:
            lookup_profile = lookup.get("profile") if isinstance(lookup.get("profile"), dict) else {}
            if lookup_profile.get("_platform_linked"):
                stored_email = video_contact_email_from_profile(lookup_profile)
                candidate_platform = (
                    _resolve_unique_platform_user_by_email(stored_email)
                    if stored_email
                    else resolve_platform_user_by_token_id(lookup.get("token_id"))
                )
                if candidate_platform is not None and candidate_platform.pk:
                    locked_platform = User.objects.select_for_update().get(
                        pk=candidate_platform.pk,
                        event__isnull=True,
                    )

    # TODO: Exception handling
    user = (
        User.objects.select_related("event")
        .select_for_update()
        .get(id=id, event_id=event_id)
    )

    if traits is not None:
        if user.traits != traits:
            AuditLog.objects.create(
                event_id=event_id,
                user=user,
                type="auth.user.traits.changed",
                data={
                    "object": str(user.pk),
                    "old": user.traits,
                    "new": traits,
                },
            )
            user.traits = traits
        user.save(update_fields=["traits"])

    sync_info = {
        "profile_changed": False,
        "committed_profile": None,
        "sync_version": user.version,
        "sibling_ids": [],
    }

    if data is not None:
        save_fields = []
        if "profile" in data and not isinstance(data["profile"], dict):
            raise ConsumerException("user.profile.invalid", "Profile must be an object.")
        if "profile" in data:
            if (
                "display_name" in data["profile"]
                and data["profile"]["display_name"] is not None
                and not isinstance(data["profile"]["display_name"], str)
            ):
                raise ConsumerException("user.profile.invalid", "Display name must be a string.")
            # Server-only keys are set by server workflows, never by the client.
            profile = {k: v for k, v in data["profile"].items() if k not in PRIVATE_PROFILE_KEYS}
            stored = user.profile if isinstance(user.profile, dict) else {}
            profile.update({k: v for k, v in stored.items() if k in PRIVATE_PROFILE_KEYS})
            if is_admin and user.type == User.UserType.PERSON:
                profile["_moderated_profile"] = public_profile(profile)
            elif not is_admin:
                profile.pop("_moderated_profile", None)
            data = {**data, "profile": profile}
        if "profile" in data and data["profile"] != user.profile:
            AuditLog.objects.create(
                event_id=event_id,
                user=user,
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
                user=user,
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
            sync_info["sync_version"] = user.version
            if (
                not is_admin
                and allow_platform_sync
                and "profile" in save_fields
                and user.type == User.UserType.PERSON
            ):
                if locked_platform is None:
                    platform_user = resolve_platform_user_for_video_user(user)
                    if platform_user is not None and platform_user.pk:
                        locked_platform = User.objects.select_for_update().get(
                            pk=platform_user.pk,
                            event__isnull=True,
                        )
                if locked_platform is not None:
                    new_public = public_profile(user.profile)
                    stored_platform = {**new_public, "_profile_initialized": True}
                    if locked_platform.profile != stored_platform:
                        locked_platform.profile = stored_platform
                        locked_platform.save(update_fields=["profile"])
                    sync_platform_profile_to_linked_video_users(locked_platform, exclude_user_id=user.pk)
                    sibling_ids = []
                    for _ev, siblings in _iter_event_scoped_siblings(
                        locked_platform, exclude_user_id=user.pk
                    ):
                        for sibling in siblings:
                            sibling_ids.append(sibling.pk)
                    sync_info = {
                        "profile_changed": True,
                        "committed_profile": new_public,
                        "sync_version": locked_platform.version,
                        "sibling_ids": sibling_ids,
                    }

    result = (
        user.serialize_public(
            trait_badges_map=user.event.config.get("trait_badges_map")
        )
        if serialize
        else user
    )
    if return_sync_info:
        return result, sync_info
    return result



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
    session_user=None,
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
        with_session_user=session_user,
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
        qs = qs.filter(show_publicly=True)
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
        search_fields = search_fields or []
        for field in search_fields:
            conditions.append(
                Q(**{"profile__fields__" + field + "__icontains": search_term})
            )

        if include_admin_info:
            conditions.append(Q(token_id__icontains=search_term))
            conditions.append(
                Q(email__icontains=search_term) | Q(profile__contact_email__icontains=search_term)
            )
            conditions.append(Q(wikimedia_username__icontains=search_term))

            qs = qs.annotate(id_text=Cast('id', output_field=CharField()))
            conditions.append(Q(id_text__istartswith=search_term))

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
                        profile=public_profile(u["profile"]),
                        pretalx_id=u["pretalx_id"],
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
                    _safe_str(
                        u["profile"].get("display_name")
                        if isinstance(u.get("profile"), dict)
                        else ""
                    ).lower(),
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
