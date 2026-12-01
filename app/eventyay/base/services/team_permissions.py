"""Shared permission-ceiling helpers for organizer team management."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, NamedTuple

from django.apps import apps
from django.contrib.auth.models import AnonymousUser
from django.utils.translation import gettext_lazy as _
from django_scopes import scopes_disabled

from eventyay.base.models import Organizer, Team, User
from eventyay.base.models.devices import Device
from eventyay.base.models.organizer import TeamAPIToken
from eventyay.base.models.track import Track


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

TRACK_SCOPED_PERMISSIONS = frozenset(
    {
        'is_reviewer',
        'can_change_submissions',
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
TEAMSHIFTS_GRANT_DENIED = _('You cannot grant TeamShifts roles that exceed your own access.')
SPEAKER_PRIVACY_DENIED = _('You cannot remove speaker privacy restrictions from a team you belong to.')
SPEAKER_PRIVACY_SHED_DENIED = _(
    'You cannot create, join, or leave teams in a way that removes your speaker privacy restrictions.'
)


class _ActorScope(NamedTuple):
    permissions: set[str]
    all_events: bool
    limit_event_ids: set[int]
    limit_track_ids: set[int] | None
    teamshifts_role: str
    all_teamshifts_roles: bool
    limit_teamshifts_roles: set[int]
    force_hide_speaker_names: bool
    force_hide_speaker_emails: bool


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


def _scope_from_team(team: Team) -> _ActorScope:
    limit_event_ids = set() if team.all_events else {event.pk for event in team.limit_events.all()}
    track_ids = {track.pk for track in team.limit_tracks.all()}
    return _ActorScope(
        permissions=team.permission_set(),
        all_events=bool(team.all_events),
        limit_event_ids=limit_event_ids,
        limit_track_ids=track_ids if track_ids else None,
        teamshifts_role=team.teamshifts_role or '',
        all_teamshifts_roles=bool(team.all_teamshifts_roles),
        limit_teamshifts_roles=set(team.limit_teamshifts_roles or ()),
        force_hide_speaker_names=bool(team.force_hide_speaker_names),
        force_hide_speaker_emails=bool(team.force_hide_speaker_emails),
    )


def _actor_team_scopes(
    organizer: Organizer,
    *,
    user: User | AnonymousUser | None = None,
    token: TeamAPIToken | Device | None = None,
) -> list[_ActorScope]:
    """Return actor team scopes within ``organizer``."""
    if isinstance(token, TeamAPIToken):
        if not token.active or token.team.organizer_id != organizer.pk:
            return []
        with scopes_disabled():
            team = Team.objects.filter(pk=token.team_id).prefetch_related('limit_events', 'limit_tracks').first()
            return [_scope_from_team(team)] if team is not None else []

    if isinstance(token, Device):
        if token.organizer_id != organizer.pk:
            return []
        with scopes_disabled():
            limit_ids = set() if token.all_events else set(token.limit_events.values_list('pk', flat=True))
        return [
            _ActorScope(
                permissions=token.permission_set(),
                all_events=bool(token.all_events),
                limit_event_ids=limit_ids,
                limit_track_ids=None,
                teamshifts_role='',
                all_teamshifts_roles=False,
                limit_teamshifts_roles=set(),
                force_hide_speaker_names=False,
                force_hide_speaker_emails=False,
            )
        ]

    if user is not None and user.is_authenticated and isinstance(user, User):
        with scopes_disabled():
            teams = list(user.teams.filter(organizer=organizer).prefetch_related('limit_events', 'limit_tracks'))
            return [_scope_from_team(team) for team in teams]

    return []


def get_actor_team_scopes(
    organizer: Organizer,
    *,
    user: User | AnonymousUser | None = None,
    session_key: str | None = None,
    token: TeamAPIToken | Device | None = None,
) -> list[_ActorScope] | None:
    """Return preloaded actor team scopes within ``organizer``, or None when bypassed."""
    if actor_bypasses_team_permission_ceiling(user=user, session_key=session_key):
        return None
    return _actor_team_scopes(organizer, user=user, token=token)


def get_actor_organizer_permissions(
    organizer: Organizer,
    *,
    user: User | AnonymousUser | None = None,
    session_key: str | None = None,
    token: TeamAPIToken | Device | None = None,
    actor_scopes: list[_ActorScope] | None = None,
) -> set[str] | None:
    """Return all permissions the actor holds on any team of ``organizer``, or None if unrestricted."""
    if actor_bypasses_team_permission_ceiling(user=user, session_key=session_key):
        return None
    scopes = actor_scopes if actor_scopes is not None else _actor_team_scopes(organizer, user=user, token=token)
    perms: set[str] = set()
    for scope in scopes:
        perms.update(scope.permissions)
    return perms


def _scope_covers_event(scope: _ActorScope, event_id: int) -> bool:
    return scope.all_events or event_id in scope.limit_event_ids


def _scopes_cover_event_scope(
    scopes: list[_ActorScope],
    *,
    all_events: bool,
    target_event_ids: set[int],
) -> bool:
    """Return True if at least one actor scope grants access to every target event."""
    if all_events:
        return any(scope.all_events for scope in scopes)
    if target_event_ids:
        return all(any(_scope_covers_event(scope, event_id) for scope in scopes) for event_id in target_event_ids)
    return True


def actor_covers_event_scope(
    organizer: Organizer,
    *,
    all_events: bool = False,
    limit_event_ids: Iterable[int] = (),
    user: User | AnonymousUser | None = None,
    session_key: str | None = None,
    token: TeamAPIToken | Device | None = None,
    actor_scopes: list[_ActorScope] | None = None,
) -> bool:
    """Return True if the actor holds team event access covering ``all_events`` or ``limit_event_ids``."""
    if actor_bypasses_team_permission_ceiling(user=user, session_key=session_key):
        return True
    scopes = actor_scopes if actor_scopes is not None else _actor_team_scopes(organizer, user=user, token=token)
    if not scopes:
        return False
    return _scopes_cover_event_scope(
        scopes,
        all_events=all_events,
        target_event_ids=set(limit_event_ids),
    )


def _track_scope_allows_permission(
    perm: str,
    scopes: list[_ActorScope],
    *,
    all_events: bool,
    target_event_ids: set[int],
    target_track_ids: set[int],
    track_events: dict[int, int],
) -> bool:
    qualifying = [scope for scope in scopes if perm in scope.permissions]
    if not qualifying:
        return False

    if not target_track_ids:
        if all_events:
            return any(scope.all_events and scope.limit_track_ids is None for scope in qualifying)
        if target_event_ids:
            return all(
                any(_scope_covers_event(scope, event_id) and scope.limit_track_ids is None for scope in qualifying)
                for event_id in target_event_ids
            )
        return any(scope.limit_track_ids is None for scope in qualifying)

    for track_id in target_track_ids:
        track_event_id = track_events.get(track_id)
        if track_event_id is None:
            return False
        if not any(
            _scope_covers_event(scope, track_event_id)
            and (scope.limit_track_ids is None or track_id in scope.limit_track_ids)
            for scope in qualifying
        ):
            return False
    return True


def get_actor_permission_ceiling(
    organizer: Organizer,
    *,
    all_events: bool = False,
    limit_event_ids: Iterable[int] = (),
    limit_track_ids: Iterable[int] = (),
    user: User | AnonymousUser | None = None,
    session_key: str | None = None,
    token: TeamAPIToken | Device | None = None,
    actor_scopes: list[_ActorScope] | None = None,
) -> set[str] | None:
    """Return permissions the actor may grant/manage for the given event and track scope, or None if unrestricted."""
    if actor_bypasses_team_permission_ceiling(user=user, session_key=session_key):
        return None

    scopes = actor_scopes if actor_scopes is not None else _actor_team_scopes(organizer, user=user, token=token)
    if not scopes:
        return set()

    target_event_ids = set(limit_event_ids)
    target_track_ids = set(limit_track_ids)
    ceiling: set[str] = set()
    for scope in scopes:
        ceiling.update(scope.permissions & ORGANIZER_LEVEL_PERMISSIONS)

    if all_events:
        for scope in scopes:
            if scope.all_events:
                ceiling.update(scope.permissions - ORGANIZER_LEVEL_PERMISSIONS)
    elif not target_event_ids:
        for scope in scopes:
            ceiling.update(scope.permissions - ORGANIZER_LEVEL_PERMISSIONS)
    else:
        per_event_perms: list[set[str]] = []
        for event_id in target_event_ids:
            event_allowed: set[str] = set()
            for scope in scopes:
                if _scope_covers_event(scope, event_id):
                    event_allowed.update(scope.permissions - ORGANIZER_LEVEL_PERMISSIONS)
            per_event_perms.append(event_allowed)
        ceiling.update(set.intersection(*per_event_perms))

    track_perms_present = ceiling & TRACK_SCOPED_PERMISSIONS
    if track_perms_present:
        track_events: dict[int, int] = {}
        if target_track_ids:
            # Explicit organizer-scoped authorization lookup: teams can select tracks across multiple events.
            with scopes_disabled():
                track_events = dict(
                    Track.objects.filter(event__organizer=organizer, pk__in=target_track_ids).values_list(
                        'pk', 'event_id'
                    )
                )
        for perm in tuple(track_perms_present):
            if not _track_scope_allows_permission(
                perm,
                scopes,
                all_events=all_events,
                target_event_ids=target_event_ids,
                target_track_ids=target_track_ids,
                track_events=track_events,
            ):
                ceiling.discard(perm)

    return ceiling


def actor_can_grant_teamshifts(
    organizer: Organizer,
    *,
    teamshifts_role: str,
    all_teamshifts_roles: bool = False,
    limit_teamshifts_roles: Iterable[int] = (),
    all_events: bool = False,
    limit_event_ids: Iterable[int] = (),
    user: User | AnonymousUser | None = None,
    session_key: str | None = None,
    token: TeamAPIToken | Device | None = None,
    actor_scopes: list[_ActorScope] | None = None,
) -> bool:
    """Return True if the actor holds TeamShifts access covering the target role, roles, and events."""
    if not teamshifts_role:
        return True
    if actor_bypasses_team_permission_ceiling(user=user, session_key=session_key):
        return True

    scopes = actor_scopes if actor_scopes is not None else _actor_team_scopes(organizer, user=user, token=token)
    if not scopes:
        return False

    target_event_ids = set(limit_event_ids)
    target_role_ids = set(limit_teamshifts_roles)

    def _scope_allows_role_level(scope: _ActorScope) -> bool:
        if teamshifts_role == 'coordinator':
            return scope.teamshifts_role == 'coordinator'
        if teamshifts_role == 'lead':
            if all_teamshifts_roles:
                return scope.teamshifts_role == 'coordinator' or (
                    scope.teamshifts_role == 'lead' and scope.all_teamshifts_roles
                )
            return scope.teamshifts_role in ('coordinator', 'lead')
        return False

    qualifying = [scope for scope in scopes if _scope_allows_role_level(scope)]
    if not qualifying:
        return False

    if all_events:
        if not any(scope.all_events for scope in qualifying):
            return False
    elif target_event_ids:
        if not all(any(_scope_covers_event(scope, eid) for scope in qualifying) for eid in target_event_ids):
            return False

    if teamshifts_role == 'lead' and not all_teamshifts_roles and target_role_ids:
        role_events: dict[int, int] = {}
        if apps.is_installed('teamshifts'):
            TeamRole = apps.get_model('teamshifts', 'TeamRole')
            # Explicit organizer-scoped authorization lookup: teams can select TeamShifts roles across events.
            with scopes_disabled():
                role_events = dict(
                    TeamRole.objects.filter(event__organizer=organizer, pk__in=target_role_ids).values_list(
                        'pk', 'event_id'
                    )
                )
        for role_id in target_role_ids:
            role_event_id = role_events.get(role_id)
            if role_event_id is None:
                return False
            if not any(
                _scope_covers_event(scope, role_event_id)
                and (
                    scope.teamshifts_role == 'coordinator'
                    or scope.all_teamshifts_roles
                    or role_id in scope.limit_teamshifts_roles
                )
                for scope in qualifying
            ):
                return False

    return True


def _scopes_overlap(
    scope: _ActorScope,
    *,
    all_events: bool,
    target_event_ids: set[int],
) -> bool:
    if scope.all_events:
        return True
    if all_events:
        return bool(scope.limit_event_ids)
    if target_event_ids:
        return bool(scope.limit_event_ids & target_event_ids)
    return True


def actor_required_speaker_privacy(
    organizer: Organizer,
    *,
    all_events: bool = False,
    limit_event_ids: Iterable[int] = (),
    user: User | AnonymousUser | None = None,
    session_key: str | None = None,
    token: TeamAPIToken | Device | None = None,
    actor_scopes: list[_ActorScope] | None = None,
) -> set[str]:
    """Return speaker privacy flags enforced on any overlapping team the actor belongs to."""
    if actor_bypasses_team_permission_ceiling(user=user, session_key=session_key):
        return set()

    target_event_ids = set(limit_event_ids)
    scopes = actor_scopes if actor_scopes is not None else _actor_team_scopes(organizer, user=user, token=token)
    required: set[str] = set()
    for scope in scopes:
        if not _scopes_overlap(scope, all_events=all_events, target_event_ids=target_event_ids):
            continue
        if scope.force_hide_speaker_names:
            required.add('force_hide_speaker_names')
        if scope.force_hide_speaker_emails:
            required.add('force_hide_speaker_emails')
    return required


def actor_can_manage_team(
    organizer: Organizer,
    team: Team,
    *,
    user: User | AnonymousUser | None = None,
    session_key: str | None = None,
    token: TeamAPIToken | Device | None = None,
    actor_scopes: list[_ActorScope] | None = None,
) -> bool:
    """Return True if the actor's ceiling covers all permissions, event/track scope, and TeamShifts access."""
    if team.organizer_id != organizer.pk:
        return False
    with scopes_disabled():
        limit_event_ids = () if team.all_events else tuple(event.pk for event in team.limit_events.all())
        limit_track_ids = tuple(track.pk for track in team.limit_tracks.all())
    if not actor_bypasses_team_permission_ceiling(user=user, session_key=session_key):
        scopes = actor_scopes if actor_scopes is not None else _actor_team_scopes(organizer, user=user, token=token)
        if not actor_covers_event_scope(
            organizer,
            all_events=bool(team.all_events),
            limit_event_ids=limit_event_ids,
            user=user,
            session_key=session_key,
            token=token,
            actor_scopes=scopes,
        ):
            return False
    else:
        scopes = None
    ceiling = get_actor_permission_ceiling(
        organizer,
        all_events=bool(team.all_events),
        limit_event_ids=limit_event_ids,
        limit_track_ids=limit_track_ids,
        user=user,
        session_key=session_key,
        token=token,
        actor_scopes=scopes,
    )
    if ceiling is not None and not team.permission_set().issubset(ceiling):
        return False
    return actor_can_grant_teamshifts(
        organizer,
        teamshifts_role=team.teamshifts_role or '',
        all_teamshifts_roles=bool(team.all_teamshifts_roles),
        limit_teamshifts_roles=team.limit_teamshifts_roles or (),
        all_events=bool(team.all_events),
        limit_event_ids=limit_event_ids,
        user=user,
        session_key=session_key,
        token=token,
        actor_scopes=scopes,
    )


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


def _actor_other_teams(
    organizer: Organizer,
    *,
    exclude_team_pk: int,
    acting_user: User,
) -> list[Team]:
    with scopes_disabled():
        return list(
            acting_user.teams.filter(organizer=organizer)
            .exclude(pk=exclude_team_pk)
            .prefetch_related('limit_events', 'limit_tracks')
        )


def actor_can_remove_team_member(
    organizer: Organizer,
    team: Team,
    target_user: User,
    *,
    acting_user: User | AnonymousUser | None = None,
    session_key: str | None = None,
    token: TeamAPIToken | Device | None = None,
) -> bool:
    """Prevent self-removal from a privacy-restricted team if another overlapping team lacks the restriction."""
    if actor_bypasses_team_permission_ceiling(user=acting_user, session_key=session_key):
        return True
    if not isinstance(acting_user, User) or not acting_user.is_authenticated:
        return True
    if target_user.pk != acting_user.pk:
        return True
    if not (team.force_hide_speaker_names or team.force_hide_speaker_emails):
        return True

    with scopes_disabled():
        team_event_ids = set() if team.all_events else set(team.limit_events.values_list('pk', flat=True))
        other_teams = _actor_other_teams(organizer, exclude_team_pk=team.pk, acting_user=acting_user)

    for other in other_teams:
        other_scope = _scope_from_team(other)
        if not _scopes_overlap(other_scope, all_events=bool(team.all_events), target_event_ids=team_event_ids):
            continue
        if not (other.is_reviewer or other.can_change_submissions):
            continue
        if team.force_hide_speaker_names and not other.force_hide_speaker_names:
            return False
        if team.force_hide_speaker_emails and not other.force_hide_speaker_emails:
            return False
    return True


def actor_can_narrow_team_privacy(
    organizer: Organizer,
    team: Team,
    *,
    target_all_events: bool,
    target_limit_event_ids: Iterable[int],
    user: User | AnonymousUser | None = None,
    session_key: str | None = None,
    token: TeamAPIToken | Device | None = None,
) -> bool:
    """Prevent removing events from a team with ``force_hide_speaker_emails`` if another team lacks it there."""
    if target_all_events or not getattr(team, 'force_hide_speaker_emails', False):
        return True
    if actor_bypasses_team_permission_ceiling(user=user, session_key=session_key):
        return True
    if not isinstance(user, User) or not user.is_authenticated:
        return True
    if not actor_belongs_to_team(team, user=user, token=token):
        return True

    target_event_ids = set(target_limit_event_ids)
    with scopes_disabled():
        existing_event_ids = set() if team.all_events else set(team.limit_events.values_list('pk', flat=True))
        if not team.all_events and not (existing_event_ids - target_event_ids):
            return True
        other_teams = _actor_other_teams(organizer, exclude_team_pk=team.pk, acting_user=user)
        removed_all_events_gap = team.all_events and organizer.events.exclude(pk__in=target_event_ids).exists()

    removed_event_ids = existing_event_ids - target_event_ids
    for other in other_teams:
        if not (other.is_reviewer or other.can_change_submissions) or other.force_hide_speaker_emails:
            continue
        other_scope = _scope_from_team(other)
        if team.all_events:
            if other_scope.all_events:
                if removed_all_events_gap:
                    return False
            elif other_scope.limit_event_ids - target_event_ids:
                return False
        elif _scopes_overlap(other_scope, all_events=False, target_event_ids=removed_event_ids):
            return False
    return True


def actor_can_invite_to_team(
    organizer: Organizer,
    team: Team,
    email: str,
    *,
    acting_user: User | AnonymousUser | None = None,
    session_key: str | None = None,
) -> bool:
    """Prevent a privacy-restricted actor from inviting themselves into an unflagged talk/reviewer team."""
    if actor_bypasses_team_permission_ceiling(user=acting_user, session_key=session_key):
        return True
    if not isinstance(acting_user, User) or not acting_user.is_authenticated:
        return True
    if (email or '').strip().casefold() != (acting_user.email or '').strip().casefold():
        return True
    if not (team.is_reviewer or team.can_change_submissions):
        return True

    with scopes_disabled():
        limit_event_ids = () if team.all_events else tuple(team.limit_events.values_list('pk', flat=True))
    required = actor_required_speaker_privacy(
        organizer,
        all_events=bool(team.all_events),
        limit_event_ids=limit_event_ids,
        user=acting_user,
        session_key=session_key,
    )
    for field_name in required:
        if not getattr(team, field_name, False):
            return False
    return True


def actor_can_delete_team(
    organizer: Organizer,
    team: Team,
    *,
    acting_user: User | AnonymousUser | None = None,
    session_key: str | None = None,
    token: TeamAPIToken | Device | None = None,
) -> bool:
    """Prevent a member from deleting a privacy-restricted team when doing so removes their restriction."""
    if not isinstance(acting_user, User) or not acting_user.is_authenticated:
        return True
    if not actor_belongs_to_team(team, user=acting_user):
        return True
    return actor_can_remove_team_member(
        organizer,
        team,
        acting_user,
        acting_user=acting_user,
        session_key=session_key,
        token=token,
    )


def actor_can_mint_team_token(
    organizer: Organizer,
    team: Team,
    *,
    user: User | AnonymousUser | None = None,
    session_key: str | None = None,
    token: TeamAPIToken | Device | None = None,
    actor_scopes: list[_ActorScope] | None = None,
) -> bool:
    """Prevent a privacy-restricted actor from creating tokens for an unflagged talk/reviewer team."""
    if not (team.is_reviewer or team.can_change_submissions):
        return True
    if actor_bypasses_team_permission_ceiling(user=user, session_key=session_key):
        return True
    with scopes_disabled():
        limit_event_ids = () if team.all_events else tuple(event.pk for event in team.limit_events.all())
    required = actor_required_speaker_privacy(
        organizer,
        all_events=bool(team.all_events),
        limit_event_ids=limit_event_ids,
        user=user,
        session_key=session_key,
        token=token,
        actor_scopes=actor_scopes,
    )
    return all(getattr(team, field_name, False) for field_name in required)
