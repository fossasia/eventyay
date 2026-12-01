from collections.abc import Iterable

from rest_framework import exceptions
from rest_framework.request import Request

from eventyay.base.models import Organizer, Team, User
from eventyay.base.models.organizer import TeamAPIToken
from eventyay.base.services.organizer_creation import (
    CORE_TEAM_LAST_MEMBER,
    CORE_TEAM_MEMBERS_DENIED,
    can_manage_team_members,
    removes_last_active_core_member,
)
from eventyay.base.services.team_permissions import (
    SPEAKER_PRIVACY_DENIED,
    TEAM_GRANT_DENIED,
    TEAM_MANAGE_DENIED,
    TEAM_MEMBERSHIP_DENIED,
    actor_belongs_to_team,
    actor_bypasses_team_permission_ceiling,
    actor_can_manage_team,
    canonical_permission_name,
    get_actor_permission_ceiling,
    resolve_actor_from_request,
)


def ensure_can_manage_team(
    request: Request,
    team: Team,
    *,
    organizer: Organizer | None = None,
    message: str = TEAM_MANAGE_DENIED,
) -> None:
    """Refuse modifications or deletions of a team whose permissions exceed the actor's ceiling."""
    user, session_key, token = resolve_actor_from_request(request)
    target_organizer = organizer or team.organizer
    if not actor_can_manage_team(
        target_organizer,
        team,
        user=user,
        session_key=session_key,
        token=token,
    ):
        raise exceptions.PermissionDenied(message)


def ensure_can_manage_team_members(request: Request, team: Team) -> None:
    """Refuse member/token changes to core teams by non-core actors or teams above the actor's ceiling."""
    token = request.auth if isinstance(request.auth, TeamAPIToken) else None
    session_key = request.session.session_key if (hasattr(request, 'session') and request.auth is None) else None
    if not can_manage_team_members(team, user=request.user, session_key=session_key, token=token):
        raise exceptions.PermissionDenied(CORE_TEAM_MEMBERS_DENIED)
    ensure_can_manage_team(request, team, message=TEAM_MEMBERSHIP_DENIED)


def ensure_core_team_keeps_a_member(team: Team, user: User) -> None:
    if removes_last_active_core_member(team, user):
        raise exceptions.ValidationError(str(CORE_TEAM_LAST_MEMBER))


def validate_team_ceiling_for_serializer(
    *,
    request: Request | None,
    organizer: Organizer | None,
    instance: Team | None,
    target_all_events: bool,
    target_limit_event_ids: Iterable[int],
    target_permissions: dict[str, bool],
    target_speaker_privacy: dict[str, bool] | None = None,
) -> None:
    """Validate DRF TeamSerializer payload against the actor's permission ceiling."""
    if request is None or organizer is None:
        return

    user, session_key, token = resolve_actor_from_request(request)
    if actor_bypasses_team_permission_ceiling(user=user, session_key=session_key):
        return

    if instance is not None and instance.pk:
        if not actor_can_manage_team(
            organizer,
            instance,
            user=user,
            session_key=session_key,
            token=token,
        ):
            raise exceptions.PermissionDenied(TEAM_MANAGE_DENIED)

        if target_speaker_privacy and actor_belongs_to_team(instance, user=user, token=token):
            privacy_errors = {
                field_name: SPEAKER_PRIVACY_DENIED
                for field_name, enabled in target_speaker_privacy.items()
                if getattr(instance, field_name, False) and not enabled
            }
            if privacy_errors:
                raise exceptions.ValidationError(privacy_errors)

    ceiling = get_actor_permission_ceiling(
        organizer,
        all_events=target_all_events,
        limit_event_ids=target_limit_event_ids,
        user=user,
        session_key=session_key,
        token=token,
    )
    if ceiling is None:
        return

    errors: dict[str, object] = {}
    for field_name, enabled in target_permissions.items():
        if not enabled:
            continue
        canonical = canonical_permission_name(field_name)
        implied = Team.PERMISSION_IMPLICATIONS.get(canonical, ())
        if canonical not in ceiling or any(perm not in ceiling for perm in implied):
            errors[field_name] = TEAM_GRANT_DENIED

    if errors:
        raise exceptions.ValidationError(errors)
