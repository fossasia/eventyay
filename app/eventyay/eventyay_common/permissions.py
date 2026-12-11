"""Shared permission helpers for eventyay_common and related UI."""

from collections.abc import Iterable
from typing import cast
from urllib.parse import urlparse

from django.contrib.auth.models import AnonymousUser
from django.db.models import Prefetch, Q
from django.http import HttpRequest
from django.urls import Resolver404, get_script_prefix, resolve, reverse

from eventyay.base.models import Event, Organizer, Team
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


def review_only_event_ids(
    user: User,
    events: Iterable[Event],
    request: HttpRequest | None = None,
) -> frozenset[int]:
    event_list = list(events)
    if not event_list or not user.is_authenticated:
        return frozenset()
    session_key = request.session.session_key if request is not None else None
    if user.has_active_staff_session(session_key):
        return frozenset()

    organizer_ids = {event.organizer_id for event in event_list}
    event_ids = [event.pk for event in event_list]
    teams = list(
        user.teams.filter(organizer_id__in=organizer_ids)
        .distinct()
        .prefetch_related(
            Prefetch(
                'limit_events',
                queryset=Event.objects.filter(pk__in=event_ids).only('pk', 'organizer_id'),
            )
        )
    )
    permissions_by_event: dict[int, set[str]] = {event.pk: set() for event in event_list}
    events_by_organizer: dict[int, list[Event]] = {}
    for event in event_list:
        events_by_organizer.setdefault(event.organizer_id, []).append(event)

    for team in teams:
        granted = team.permission_set()
        if team.all_events:
            for event in events_by_organizer.get(team.organizer_id, ()):
                permissions_by_event[event.pk].update(granted)
            continue
        for limited_event in team.limit_events.all():
            if limited_event.organizer_id != team.organizer_id:
                continue
            bucket = permissions_by_event.get(limited_event.pk)
            if bucket is not None:
                bucket.update(granted)

    return frozenset(
        event_id for event_id, permissions in permissions_by_event.items() if permissions == frozenset({'is_reviewer'})
    )


def managed_event_entry_url(event: Event, *, review_only: bool) -> str:
    kwargs = {'organizer': event.organizer.slug, 'event': event.slug}
    if review_only:
        return reverse('orga:reviews.dashboard', kwargs=kwargs)
    return reverse('eventyay_common:event.index', kwargs=kwargs)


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
        user.get_organizers_with_permission('can_create_events', request=request)
        .filter(pk__in=organizer_ids)
        .values_list('pk', flat=True)
    )
    if not creatable_organizer_ids:
        return frozenset()

    candidate_events = [
        event for event in event_list if event.organizer_id in creatable_organizer_ids
    ]
    implying_perms = [
        perm
        for perm, implied in Team.PERMISSION_IMPLICATIONS.items()
        if 'can_change_event_settings' in implied
    ]
    settings_q = Q(can_change_event_settings=True)
    for perm in implying_perms:
        settings_q |= Q(**{perm: True})

    team_grants = user.teams.filter(
        settings_q,
        organizer_id__in=creatable_organizer_ids,
    ).values_list('organizer_id', 'all_events', 'limit_events__id')

    all_events_orgs: set[int] = set()
    limited_org_events: set[tuple[int, int]] = set()
    for organizer_id, all_events, limited_event_id in team_grants:
        if all_events:
            all_events_orgs.add(organizer_id)
        elif limited_event_id is not None:
            limited_org_events.add((organizer_id, limited_event_id))

    return frozenset(
        event.pk
        for event in candidate_events
        if event.organizer_id in all_events_orgs
        or (event.organizer_id, event.pk) in limited_org_events
    )


def filter_timeline_entry_for_ticket_access(entry, has_ticket_access):
    """Hide pretix control edit links on the common dashboard timeline for talk-only users."""
    if has_ticket_access or not entry.edit_url:
        return entry
    if _is_control_url(entry.edit_url):
        return entry._replace(edit_url=None)
    return entry
