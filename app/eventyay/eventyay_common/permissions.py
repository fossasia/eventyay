"""Shared permission helpers for eventyay_common and related UI."""

from collections.abc import Iterable
from typing import cast
from urllib.parse import urlparse

from django.contrib.auth.models import AnonymousUser
from django.http import HttpRequest
from django.urls import Resolver404, get_script_prefix, resolve, reverse

from eventyay.base.models import Event, Organizer
from eventyay.base.models.auth import User
from eventyay.eventyay_common.video.permissions import VIDEO_PERMISSION_DEFINITIONS


TICKET_DASHBOARD_PERMISSIONS = (
    'can_view_orders',
    'can_change_orders',
    'can_change_items',
    'can_change_event_settings',
    'can_checkin_orders',
    'can_view_vouchers',
    'can_change_vouchers',
)

TALK_DASHBOARD_PERMISSIONS = (
    'can_change_submissions',
    'is_reviewer',
)

VIDEO_DASHBOARD_PERMISSIONS = tuple(VIDEO_PERMISSION_DEFINITIONS.keys())

_EVENT_DASHBOARD_ACCESS_CACHE_ATTR = '_eventyay_event_dashboard_access'


def get_cached_event_dashboard_access(
    request: HttpRequest,
    user: User,
    organizer: Organizer,
    event: Event,
) -> dict[str, bool]:
    """Return per-request cached dashboard access flags for an event."""
    cache = getattr(request, _EVENT_DASHBOARD_ACCESS_CACHE_ATTR, None)
    if cache is None:
        cache = {}
        setattr(request, _EVENT_DASHBOARD_ACCESS_CACHE_ATTR, cache)

    cache_key = (organizer.pk, event.pk)
    if cache_key not in cache:
        cache[cache_key] = {
            'has_ticket_access': user_has_ticket_dashboard_access(
                user, organizer, event, request=request
            ),
            'has_talk_access': user_has_talk_dashboard_access(
                user, organizer, event, request=request
            ),
            'has_video_access': user_has_video_dashboard_access(
                user, organizer, event, request=request
            ),
            'can_view_orders': user.is_authenticated
            and user.has_event_permission(
                organizer, event, 'can_view_orders', request=request
            ),
            'can_change_event_settings': user.is_authenticated
            and user.has_event_permission(
                organizer,
                event,
                'can_change_event_settings',
                request=request,
            ),
        }
    return cache[cache_key]


def user_has_ticket_dashboard_access(
    user: User,
    organizer: Organizer,
    event: Event,
    request: HttpRequest | None = None,
) -> bool:
    if not user.is_authenticated:
        return False
    return bool(
        user.has_event_permission(
            organizer,
            event,
            TICKET_DASHBOARD_PERMISSIONS,
            request=request,
        )
    )


def user_has_talk_dashboard_access(
    user: User,
    organizer: Organizer,
    event: Event,
    request: HttpRequest | None = None,
) -> bool:
    if not user.is_authenticated:
        return False
    return bool(
        user.has_event_permission(
            organizer,
            event,
            TALK_DASHBOARD_PERMISSIONS,
            request=request,
        )
    )


def user_has_video_dashboard_access(
    user: User,
    organizer: Organizer,
    event: Event,
    request: HttpRequest | None = None,
) -> bool:
    if not user.is_authenticated:
        return False
    return bool(
        user.has_event_permission(
            organizer,
            event,
            VIDEO_DASHBOARD_PERMISSIONS,
            request=request,
        )
    )


def _control_path_prefix() -> str:
    """Path prefix for URLs in the ``control`` namespace (includes ``FORCE_SCRIPT_NAME``)."""
    return urlparse(reverse('control:index')).path.rstrip('/')


def _is_control_url(url: str) -> bool:
    """True when ``url`` resolves to a view in the ``control`` URL namespace."""
    if not url:
        return False
    path = urlparse(url).path
    if not path.startswith('/'):
        path = f'/{path}'
    control_prefix = _control_path_prefix()
    script_prefix = get_script_prefix().rstrip('/')

    if path == control_prefix or path == f'{control_prefix}/':
        return True

    resolve_path = path
    if script_prefix and resolve_path.startswith(f'{script_prefix}/'):
        resolve_path = resolve_path[len(script_prefix) :]
        if not resolve_path.startswith('/'):
            resolve_path = f'/{resolve_path}'
    try:
        match = resolve(resolve_path)
    except Resolver404:
        return path.startswith(f'{control_prefix}/')
    return bool(match.namespaces and match.namespaces[0] == 'control')


def get_cloneable_event_ids(
    request: HttpRequest,
    events: Iterable[Event],
) -> frozenset[int]:
    """Return IDs of events in ``events`` that the current user may clone."""
    event_list = list(events)
    if not event_list:
        return frozenset()

    user = cast(User | AnonymousUser, request.user)
    if not user.is_authenticated:
        return frozenset()

    if user.has_active_staff_session(request.session.session_key):
        return frozenset(event.pk for event in event_list)

    organizer_ids = {event.organizer_id for event in event_list}
    creatable_organizer_ids = set(
        user.teams.filter(
            organizer_id__in=organizer_ids,
            can_create_events=True,
        ).values_list('organizer_id', flat=True)
    )
    if not creatable_organizer_ids:
        return frozenset()

    candidate_event_ids = [
        event.pk for event in event_list if event.organizer_id in creatable_organizer_ids
    ]
    return frozenset(
        user.get_events_with_permission('can_change_event_settings', request=request)
        .filter(pk__in=candidate_event_ids)
        .values_list('pk', flat=True)
    )


def filter_timeline_entry_for_ticket_access(entry, has_ticket_access):
    """Hide pretix control edit links on the common dashboard timeline for talk-only users."""
    if has_ticket_access or not entry.edit_url:
        return entry
    if _is_control_url(entry.edit_url):
        return entry._replace(edit_url=None)
    return entry
