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
    SPEAKER_PRIVACY_SHED_DENIED,
    TEAM_GRANT_DENIED,
    TEAM_MANAGE_DENIED,
    TEAM_MEMBERSHIP_DENIED,
    TEAMSHIFTS_GRANT_DENIED,
    actor_belongs_to_team,
    actor_bypasses_team_permission_ceiling,
    actor_can_delete_team,
    actor_can_grant_teamshifts,
    actor_can_invite_to_team,
    actor_can_manage_team,
    actor_can_mint_team_token,
    actor_can_narrow_team_privacy,
    actor_can_remove_team_member,
    actor_covers_event_scope,
    actor_required_speaker_privacy,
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


def ensure_can_remove_team_member(request: Request, team: Team, target_user: User) -> None:
    user, session_key, token = resolve_actor_from_request(request)
    if not actor_can_remove_team_member(
        team.organizer,
        team,
        target_user,
        acting_user=user,
        session_key=session_key,
        token=token,
    ):
        raise exceptions.PermissionDenied(SPEAKER_PRIVACY_SHED_DENIED)


def ensure_can_invite_to_team(request: Request, team: Team, email: str) -> None:
    user, session_key, _token = resolve_actor_from_request(request)
    if not actor_can_invite_to_team(
        team.organizer,
        team,
        email,
        acting_user=user,
        session_key=session_key,
    ):
        raise exceptions.PermissionDenied(SPEAKER_PRIVACY_SHED_DENIED)


def ensure_can_delete_team(request: Request, team: Team) -> None:
    user, session_key, token = resolve_actor_from_request(request)
    if not actor_can_delete_team(
        team.organizer,
        team,
        acting_user=user,
        session_key=session_key,
        token=token,
    ):
        raise exceptions.PermissionDenied(SPEAKER_PRIVACY_SHED_DENIED)


def ensure_can_mint_team_token(request: Request, team: Team) -> None:
    user, session_key, token = resolve_actor_from_request(request)
    if not actor_can_mint_team_token(
        team.organizer,
        team,
        user=user,
        session_key=session_key,
        token=token,
    ):
        raise exceptions.PermissionDenied(SPEAKER_PRIVACY_SHED_DENIED)


def validate_team_ceiling_for_serializer(
    *,
    request: Request | None,
    organizer: Organizer | None,
    instance: Team | None,
    target_all_events: bool,
    target_limit_event_ids: Iterable[int],
    target_limit_track_ids: Iterable[int] = (),
    target_permissions: dict[str, bool],
    target_speaker_privacy: dict[str, bool] | None = None,
) -> None:
    """Validate DRF TeamSerializer payload against the actor's permission ceiling."""
    if request is None or organizer is None:
        return

    user, session_key, token = resolve_actor_from_request(request)
    if actor_bypasses_team_permission_ceiling(user=user, session_key=session_key):
        return

    event_ids = list(target_limit_event_ids)
    track_ids = list(target_limit_track_ids)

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

        if not actor_can_narrow_team_privacy(
            organizer,
            instance,
            target_all_events=target_all_events,
            target_limit_event_ids=event_ids,
            user=user,
            session_key=session_key,
            token=token,
        ):
            raise exceptions.ValidationError({'limit_events': SPEAKER_PRIVACY_SHED_DENIED})

    grants_talk_access = bool(target_permissions.get('is_reviewer') or target_permissions.get('can_change_submissions'))
    if (
        target_speaker_privacy is not None
        and grants_talk_access
        and (instance is None or not instance.pk or actor_belongs_to_team(instance, user=user, token=token))
    ):
        required_privacy = actor_required_speaker_privacy(
            organizer,
            all_events=target_all_events,
            limit_event_ids=event_ids,
            user=user,
            session_key=session_key,
            token=token,
        )
        shed_errors = {
            field_name: SPEAKER_PRIVACY_SHED_DENIED
            for field_name in required_privacy
            if not target_speaker_privacy.get(field_name)
        }
        if shed_errors:
            raise exceptions.ValidationError(shed_errors)

    ceiling = get_actor_permission_ceiling(
        organizer,
        all_events=target_all_events,
        limit_event_ids=event_ids,
        limit_track_ids=track_ids,
        user=user,
        session_key=session_key,
        token=token,
    )
    if ceiling is None:
        return

    errors: dict[str, object] = {}
    if not actor_covers_event_scope(
        organizer,
        all_events=target_all_events,
        limit_event_ids=event_ids,
        user=user,
        session_key=session_key,
        token=token,
    ):
        errors['all_events' if target_all_events else 'limit_events'] = TEAM_GRANT_DENIED

    if instance is not None and instance.pk and getattr(instance, 'teamshifts_role', ''):
        if not actor_can_grant_teamshifts(
            organizer,
            teamshifts_role=instance.teamshifts_role,
            all_teamshifts_roles=bool(instance.all_teamshifts_roles),
            limit_teamshifts_roles=instance.limit_teamshifts_roles or (),
            all_events=target_all_events,
            limit_event_ids=event_ids,
            user=user,
            session_key=session_key,
            token=token,
        ):
            scope_field = 'all_events' if target_all_events else 'limit_events'
            errors.setdefault(scope_field, TEAMSHIFTS_GRANT_DENIED)

    for field_name, enabled in target_permissions.items():
        if not enabled:
            continue
        canonical = canonical_permission_name(field_name)
        implied = Team.PERMISSION_IMPLICATIONS.get(canonical, ())
        if canonical not in ceiling or any(perm not in ceiling for perm in implied):
            errors[field_name] = TEAM_GRANT_DENIED

    if errors:
        raise exceptions.ValidationError(errors)
