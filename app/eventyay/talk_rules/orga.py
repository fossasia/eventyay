import rules

from eventyay.talk_rules.tracks import applicable_talk_teams


def team_hides_speaker_emails(team) -> bool:
    """Hiding speaker names also hides email addresses."""
    return bool(team.force_hide_speaker_names or team.force_hide_speaker_emails)


def all_teams_require(teams, requirement) -> bool:
    """True when the user has teams and every one of them meets ``requirement``.

    A restriction from one team does not remove access granted by another team.
    """
    teams = list(teams)
    return bool(teams) and all(requirement(team) for team in teams)


@rules.predicate
def can_view_speaker_names(user, obj):
    """ONLY in use with users who don't have change permissions."""
    if not user.is_authenticated:
        return False
    event = obj.event
    if all_teams_require(
        applicable_talk_teams(event, user, prefetch_tracks=False),
        lambda team: team.force_hide_speaker_names,
    ):
        return False
    return bool(event.active_review_phase and event.active_review_phase.can_see_speaker_names)


@rules.predicate
def is_reviewer_only_for_event(user, obj):
    """True for reviewer team members who do not have submission write access."""
    if not user.is_authenticated:
        return False
    event = getattr(obj, 'event', obj)
    in_reviewer_team = event.teams.filter(members__in=[user], is_reviewer=True).exists()
    return bool(
        in_reviewer_team
        and user.has_perm('base.orga_list_submission', event)
        and not user.has_perm('base.orga_update_submission', event)
    )


@rules.predicate
def can_view_speaker_emails(user, obj):
    """ONLY in use with users who don't have change permissions."""
    if not user.is_authenticated:
        return False
    event = obj.event
    if all_teams_require(
        applicable_talk_teams(event, user, prefetch_tracks=False),
        team_hides_speaker_emails,
    ):
        return False
    return can_view_speaker_names(user, obj)


@rules.predicate
def enforces_hide_speaker_emails(user, obj):
    if not user.is_authenticated:
        return False
    event = getattr(obj, 'event', obj)
    return all_teams_require(
        applicable_talk_teams(event, user, prefetch_tracks=False),
        team_hides_speaker_emails,
    )


@rules.predicate
def enforces_hide_speaker_names(user, obj):
    if not user.is_authenticated:
        return False
    event = getattr(obj, 'event', obj)
    return all_teams_require(
        applicable_talk_teams(event, user, prefetch_tracks=False),
        lambda team: team.force_hide_speaker_names,
    )
