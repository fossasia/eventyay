"""Shared permission-ceiling helpers for organizer team management."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from django.contrib.auth.models import AnonymousUser
from django.utils.translation import gettext_lazy as _
from django_scopes import scopes_disabled

from eventyay.base.models import Organizer, Team, User
from eventyay.base.models.devices import Device
from eventyay.base.models.organizer import TeamAPIToken


if TYPE_CHECKING:
    from django.http import HttpRequest
    from rest_framework.request import Request


ORGANIZER_LEVEL_PERMISSIONS = frozenset(
    {
        'can_create_events',
        'can_change_teams',
        'can_change_organizer_settings',
        'can_manage_gift_cards',
    }
)

PERMISSION_ALIASES = {
    'can_change_organiser_settings': 'can_change_organizer_settings',
}

SPEAKER_PRIVACY_FIELDS = (
    'force_hide_speaker_names',
    'force_hide_speaker_emails',
)

TEAM_MANAGE_DENIED = _('You cannot modify or delete a team with permissions beyond your own.')
TEAM_MEMBERSHIP_DENIED = _('You cannot manage members or tokens of a team with permissions beyond your own.')
TEAM_GRANT_DENIED = _('You cannot grant permissions that you do not hold yourself.')
SPEAKER_PRIVACY_DENIED = _('You cannot remove speaker privacy restrictions from a team you belong to.')


def canonical_permission_name(field_name: str) -> str:
    """Map alias field names (e.g. British spelling) to canonical Team model permission names."""
    return PERMISSION_ALIASES.get(field_name, field_name)


def resolve_actor_from_request(
    request: HttpRequest | Request,
) -> tuple[User | AnonymousUser | None, str | None, TeamAPIToken | Device | None]:
    """Extract the acting user, browser session key, and token credential from a Django or DRF request."""
    auth = getattr(request, 'auth', None)
    token = auth if isinstance(auth, (TeamAPIToken, Device)) else None
    user = None if token is not None else request.user
    session = getattr(request, 'session', None)
    # Token-authenticated API requests must not inherit a browser staff session.
    session_key = session.session_key if (session is not None and auth is None) else None
    return user, session_key, token


def actor_bypasses_team_permission_ceiling(
    *,
    user: User | AnonymousUser | None = None,
    session_key: str | None = None,
) -> bool:
    """Return True when the actor is a superuser or holds an active staff session."""
    if user is None:
        return False
    if user.is_superuser:
        return True
    if user.is_authenticated and session_key and isinstance(user, User):
        return user.has_active_staff_session(session_key)
    return False


def _actor_team_scopes(
    organizer: Organizer,
    *,
    user: User | AnonymousUser | None = None,
    token: TeamAPIToken | Device | None = None,
) -> list[tuple[set[str], bool, set[int]]]:
    """Return ``(permission_set, all_events, limit_event_ids)`` tuples for the actor within ``organizer``."""
    if isinstance(token, TeamAPIToken):
        if not token.active or token.team.organizer_id != organizer.pk:
            return []
        with scopes_disabled():
            limit_ids = (
                set()
                if token.team.all_events
                else set(token.team.limit_events.values_list('pk', flat=True))
            )
        return [(token.team.permission_set(), bool(token.team.all_events), limit_ids)]

    if isinstance(token, Device):
        if token.organizer_id != organizer.pk:
            return []
        with scopes_disabled():
            limit_ids = (
                set()
                if token.all_events
                else set(token.limit_events.values_list('pk', flat=True))
            )
        return [(token.permission_set(), bool(token.all_events), limit_ids)]

    if user is not None and user.is_authenticated and isinstance(user, User):
        with scopes_disabled():
            teams = list(user.teams.filter(organizer=organizer).prefetch_related('limit_events'))
            return [
                (
                    team.permission_set(),
                    bool(team.all_events),
                    set() if team.all_events else {event.pk for event in team.limit_events.all()},
                )
                for team in teams
            ]

    return []


def get_actor_organizer_permissions(
    organizer: Organizer,
    *,
    user: User | AnonymousUser | None = None,
    session_key: str | None = None,
    token: TeamAPIToken | Device | None = None,
) -> set[str] | None:
    """Return all permissions the actor holds on any team of ``organizer``, or None if unrestricted."""
    if actor_bypasses_team_permission_ceiling(user=user, session_key=session_key):
        return None
    perms: set[str] = set()
    for team_perms, _all_events, _limit_event_ids in _actor_team_scopes(organizer, user=user, token=token):
        perms.update(team_perms)
    return perms


def get_actor_permission_ceiling(
    organizer: Organizer,
    *,
    all_events: bool = False,
    limit_event_ids: Iterable[int] = (),
    user: User | AnonymousUser | None = None,
    session_key: str | None = None,
    token: TeamAPIToken | Device | None = None,
) -> set[str] | None:
    """Return permissions the actor may grant/manage for the given event scope, or None if unrestricted."""
    if actor_bypasses_team_permission_ceiling(user=user, session_key=session_key):
        return None

    scopes = _actor_team_scopes(organizer, user=user, token=token)
    if not scopes:
        return set()

    target_event_ids = set(limit_event_ids)
    ceiling: set[str] = set()
    for perms, _all_events, _limit_event_ids in scopes:
        ceiling.update(perms & ORGANIZER_LEVEL_PERMISSIONS)

    if all_events:
        for perms, team_all_events, _limit_event_ids in scopes:
            if team_all_events:
                ceiling.update(perms - ORGANIZER_LEVEL_PERMISSIONS)
        return ceiling

    if not target_event_ids:
        for perms, _all_events, _limit_event_ids in scopes:
            ceiling.update(perms - ORGANIZER_LEVEL_PERMISSIONS)
        return ceiling

    per_event_perms: list[set[str]] = []
    for event_id in target_event_ids:
        event_allowed: set[str] = set()
        for perms, team_all_events, team_event_ids in scopes:
            if team_all_events or event_id in team_event_ids:
                event_allowed.update(perms - ORGANIZER_LEVEL_PERMISSIONS)
        per_event_perms.append(event_allowed)

    ceiling.update(set.intersection(*per_event_perms))
    return ceiling


def actor_can_manage_team(
    organizer: Organizer,
    team: Team,
    *,
    user: User | AnonymousUser | None = None,
    session_key: str | None = None,
    token: TeamAPIToken | Device | None = None,
) -> bool:
    """Return True if the actor's ceiling covers all permissions and event scope of ``team``."""
    if team.organizer_id != organizer.pk:
        return False
    with scopes_disabled():
        limit_event_ids = () if team.all_events else tuple(team.limit_events.values_list('pk', flat=True))
    ceiling = get_actor_permission_ceiling(
        organizer,
        all_events=bool(team.all_events),
        limit_event_ids=limit_event_ids,
        user=user,
        session_key=session_key,
        token=token,
    )
    if ceiling is None:
        return True
    return team.permission_set().issubset(ceiling)


def actor_belongs_to_team(
    team: Team,
    *,
    user: User | AnonymousUser | None = None,
    token: TeamAPIToken | Device | None = None,
) -> bool:
    """Return True if the actor is a member of ``team`` or authenticates as one of its tokens."""
    if isinstance(token, TeamAPIToken):
        return token.active and token.team_id == team.pk
    if user is not None and user.is_authenticated and isinstance(user, User):
        with scopes_disabled():
            return team.members.filter(pk=user.pk).exists()
    return False
