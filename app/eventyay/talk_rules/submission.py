import rules
from django.db.models import BooleanField, Case, Count, Exists, F, OrderBy, OuterRef, Q, Subquery, Value, When
from django_scopes import scope

from eventyay.talk_rules.tracks import apply_team_track_limit, apply_track_limit, get_allowed_tracks

from .person import is_only_reviewer, is_reviewer


@rules.predicate
def reviewer_can_create_tags(user, obj):
    event = obj.event
    return bool(event.active_review_phase and event.active_review_phase.can_tag_submissions == 'create_tags')


@rules.predicate
def reviewer_can_change_submissions(user, obj):
    return bool(obj.event.active_review_phase and obj.event.active_review_phase.can_change_submission_state)


@rules.predicate
def reviewer_can_change_tags(user, obj):
    event = obj.event
    return bool(event.active_review_phase and event.active_review_phase.can_tag_submissions == 'use_tags')


@rules.predicate
def orga_can_change_submissions(user, obj):
    event = getattr(obj, 'event', None)
    if not user or user.is_anonymous or not obj or not event:
        return False
    if getattr(user, 'admin_mode_active', False):
        return True
    return 'can_change_submissions' in user.get_permissions_for_event(event)


orga_can_view_submissions = orga_can_change_submissions | is_reviewer
orga_or_reviewer_can_change_submission = orga_can_change_submissions | (is_reviewer & reviewer_can_change_submissions)


@rules.predicate
def use_tracks(user, obj):
    event = getattr(obj, 'event', None) or obj
    return bool(event and event.tracks.exists())


@rules.predicate
def is_cfp_open(user, obj):
    event = getattr(obj, 'event', None)
    return bool(event and event.talks_published and hasattr(event, 'cfp') and event.cfp.is_open)


def _normalize_featured_visibility(raw, default='never'):
    if isinstance(raw, bool):
        return 'always' if raw else 'never'
    if isinstance(raw, str):
        normalized = raw.strip().lower()
        if normalized in ('never', 'until_schedule', 'after_schedule', 'always'):
            return normalized
        # Migrate legacy value saved before rename.
        if normalized == 'pre_schedule':
            return 'after_schedule'
    return default


def _show_featured_visibility_setting(event, flag_key, fallback_key=None):
    """Normalized value for org featured visibility.

    One of ``never`` / ``until_schedule`` / ``after_schedule`` / ``always``.
    """
    from eventyay.base.models.event import default_feature_flags

    defaults = default_feature_flags()
    flags = event.feature_flags
    if not isinstance(flags, dict):
        flags = {}
    if flag_key in flags and flags[flag_key] is not None:
        raw = flags[flag_key]
    elif fallback_key and fallback_key in flags and flags[fallback_key] is not None:
        raw = flags[fallback_key]
    else:
        raw = defaults.get(flag_key, 'never')
    return _normalize_featured_visibility(raw, defaults.get(flag_key, 'never'))


def _show_featured_setting(event):
    """Normalized value for org setting ``show_featured`` (featured sessions)."""
    return _show_featured_visibility_setting(event, 'show_featured')


def _show_featured_speakers_setting(event):
    """Normalized value for org setting ``show_featured_speakers`` (featured speakers)."""
    return _show_featured_visibility_setting(event, 'show_featured_speakers', fallback_key='show_featured')


def show_featured_always(event):
    """Whether org setting shows the featured page even before a schedule exists."""
    return _show_featured_setting(event) == 'always'


def featured_submissions_for_event(event):
    """Public featured submissions that may appear before a schedule is released."""
    from eventyay.base.models import SubmissionStates

    return (
        event.submissions.filter(is_featured=True)
        .exclude(state__in=SubmissionStates.terminal_states)
        .select_related('event', 'event__organizer', 'submission_type')
        .prefetch_related('speakers')
        .order_by('title')
    )


def event_has_featured_submissions(event):
    return featured_submissions_for_event(event).exists()


def _event_has_published_schedule(event):
    """True once at least one schedule version has been published (``published`` is set)."""
    return event.current_schedule is not None


def are_featured_exports_available(event):
    """Public calendar/file exports require the same release as the main agenda."""
    return bool(event and event.talks_published and event.get_feature_flag('show_schedule') and event.current_schedule)


def _after_schedule_featured_speakers_visible(event):
    """Featured speakers with ``after_schedule`` wait for a released schedule version.

    Unpublishing the public timetable does not hide them again. ``Always`` is the
    setting that shows featured speakers before any version exists.
    """
    return _event_has_published_schedule(event)


def schedule_widget_featured_cache_key_part(event):
    """Vary schedule JSON cache when featured rules, popularity, or release state change."""
    popularity_enabled = bool(event.get_feature_flag('session_popularity_enabled'))
    show_schedule = bool(event.get_feature_flag('show_schedule'))
    show_accepted = bool(event.get_feature_flag('show_accepted_publicly'))
    early_speakers = bool(event.get_feature_flag('show_speakers_before_release'))
    return (
        f'sess={_show_featured_setting(event)}|'
        f'spk={_show_featured_speakers_setting(event)}|'
        f'rel={int(_event_has_published_schedule(event))}|'
        f'pub={int(show_schedule)}|'
        f'acc={int(show_accepted)}|'
        f'early={int(early_speakers)}|'
        f'pop={int(popularity_enabled)}|'
        f'popshow={int(event.session_popularity_show_on_schedule())}'
    )


def _after_schedule_featured_sessions_visible(event):
    if _event_has_published_schedule(event):
        return event.talks_published
    return event_has_featured_submissions(event)


def _featured_public_visible(event, setting_fn, after_schedule_fn):
    show = setting_fn(event)
    if show == 'never':
        return False
    if show == 'always':
        return True
    if show == 'until_schedule':
        # Teaser mode: the exact opposite of ``after_schedule``, so it stops as soon as
        # the event has ever published a schedule version.
        return not _event_has_published_schedule(event)
    return after_schedule_fn(event)


@rules.predicate
def are_featured_submissions_visible(user, event):
    """Whether org "show featured sessions" and schedule state allow public featured content.

    This predicate does **not** grant orga-only access; use ``list_featured`` (which ORs
    ``orga_can_change_submissions``) for API/orga rules. Public pages and nav must use this
    predicate so "Never" is respected for organizers viewing the public site.

    For ``after_schedule``, the featured page is available once a schedule version is
    published (and talks are published), or earlier when featured submissions exist as a
    preview before the schedule is released. For ``until_schedule``, it is the other way
    round: the page is a pre-schedule teaser and disappears once the first schedule
    version has been published.
    """
    return _featured_public_visible(event, _show_featured_setting, _after_schedule_featured_sessions_visible)


def can_use_featured_exports(user, event):
    """Whether public featured export URLs are allowed for this user and event."""
    return are_featured_submissions_visible(user, event) and are_featured_exports_available(event)


@rules.predicate
def are_featured_speakers_visible(user, event):
    """Whether public pages may show speakers marked as featured.

    Unlike :func:`are_featured_submissions_visible`, ``Always`` does not require
    ``talks_published`` or a published schedule. ``after_schedule`` waits until a
    schedule version exists, and does not depend on whether sessions are featured.
    For ``until_schedule``, they are hidden once the first schedule version has been
    published.
    """
    event_obj = getattr(event, 'event', event)
    if not event_obj:
        return False
    return _featured_public_visible(
        event_obj,
        _show_featured_speakers_setting,
        _after_schedule_featured_speakers_visible,
    )


def include_public_featured_speaker_metadata(user, event):
    """Whether schedule JSON should expose ``is_featured`` / ``featured_position``."""
    return are_featured_speakers_visible(user, event)


@rules.predicate
def is_speaker(user, obj):
    obj = getattr(obj, 'submission', obj)
    return obj and user in obj.speakers.all()


@rules.predicate
def can_be_withdrawn(user, obj):
    from eventyay.base.models import SubmissionStates

    return obj and (
        obj.state == SubmissionStates.CONFIRMED
        or SubmissionStates.WITHDRAWN in SubmissionStates.valid_next_states.get(obj.state, [])
    )


@rules.predicate
def can_be_rejected(user, obj):
    from eventyay.base.models import SubmissionStates

    return obj and SubmissionStates.REJECTED in SubmissionStates.valid_next_states.get(obj.state, [])


@rules.predicate
def can_be_accepted(user, obj):
    from eventyay.base.models import SubmissionStates

    return obj and SubmissionStates.ACCEPTED in SubmissionStates.valid_next_states.get(obj.state, [])


@rules.predicate
def can_be_confirmed(user, obj):
    from eventyay.base.models import SubmissionStates

    return obj and SubmissionStates.CONFIRMED in SubmissionStates.valid_next_states.get(obj.state, [])


@rules.predicate
def can_be_canceled(user, obj):
    from eventyay.base.models import SubmissionStates

    return obj and SubmissionStates.CANCELED in SubmissionStates.valid_next_states.get(obj.state, [])


@rules.predicate
def can_be_removed(user, obj):
    from eventyay.base.models import SubmissionStates

    return obj and SubmissionStates.DELETED in SubmissionStates.valid_next_states.get(obj.state, [])


@rules.predicate
def can_be_edited(user, obj):
    return obj and obj.editable


@rules.predicate
def can_request_speakers(user, submission):
    from eventyay.base.models import SubmissionStates

    return (
        submission.state != SubmissionStates.DRAFT
        and hasattr(submission.event, 'cfp')
        and submission.event.cfp.request_additional_speaker
    )


@rules.predicate
def reviews_are_open(user, obj):
    event = obj.event
    return bool(event.active_review_phase and event.active_review_phase.can_review)


@rules.predicate
def can_view_all_reviews(user, obj):
    event = obj.event
    return bool(event.active_review_phase and event.active_review_phase.can_see_other_reviews == 'always')


@rules.predicate
def can_view_reviewer_names(user, obj):
    event = obj.event
    return bool(event.active_review_phase and event.active_review_phase.can_see_reviewer_names)


@rules.predicate
def can_view_reviews(user, obj):
    if can_view_all_reviews(user, obj):
        return True
    phase = obj.event.active_review_phase
    return bool(phase and phase.can_see_other_reviews == 'after_review' and obj.reviews.filter(user=user).exists())


@rules.predicate
def can_be_reviewed(user, obj):
    from eventyay.base.models import SubmissionStates

    if not obj:
        return False
    obj = getattr(obj, 'submission', obj)
    phase = obj.event.active_review_phase and obj.event.active_review_phase.can_review
    state = obj.state == SubmissionStates.SUBMITTED
    return bool(state and phase)


def _reviewer_teams_for_event(user, event):
    return user.teams.filter(
        Q(all_events=True) | Q(limit_events=event),
        organizer=event.organizer,
        is_reviewer=True,
    )


def _submission_allowed_for_track_limits(submission, event, user):
    allowed = get_allowed_tracks(event, user, reviewers_only=True)
    if allowed is None:
        return True
    if not submission.track_id:
        return False
    return submission.track_id in {track.pk for track in allowed}


@rules.predicate
def has_reviewer_access(user, obj):
    from eventyay.base.models import Submission

    obj = getattr(obj, 'submission', obj)
    if not isinstance(obj, Submission):
        return False
    if not obj.event or not obj.event.active_review_phase:
        return False

    if obj.assigned_reviewers.filter(pk=user.pk).exists():
        return _submission_allowed_for_track_limits(obj, obj.event, user)

    phase = obj.event.active_review_phase
    if phase.proposal_visibility != 'all':
        return False

    teams = _reviewer_teams_for_event(user, obj.event)
    if not teams.exists():
        return False

    return teams.filter(Q(limit_tracks__isnull=True) | Q(limit_tracks=obj.track)).exists()


def annotate_reviewer_access(queryset, event, user):
    """Apply has_reviewer_access in bulk to submissions annotated with is_assigned."""
    with scope(event=event):
        phase = event.active_review_phase
        if not phase:
            return queryset.annotate(reviewer_has_access=Value(False, output_field=BooleanField()))

        allowed = get_allowed_tracks(event, user, reviewers_only=True)
        assigned = Q(is_assigned=True)
        if allowed is not None:
            assigned &= Q(track_id__in=[track.pk for track in allowed])

        access = assigned
        if phase.proposal_visibility == 'all':
            teams = _reviewer_teams_for_event(user, event).filter(
                Q(limit_tracks__isnull=True) | Q(limit_tracks=OuterRef('track_id'))
            )
            access |= Q(is_assigned=False) & Q(Exists(teams))

        return queryset.annotate(
            reviewer_has_access=Case(When(access, then=True), default=False, output_field=BooleanField())
        )


def questions_for_user(request, event, user):
    """Used to retrieve synced querysets in the orga list and the API list."""
    from django.db.models import Q

    from eventyay.base.models import TalkQuestionTarget
    from eventyay.common.permissions import is_admin_mode_active
    from eventyay.talk_rules.orga import can_view_speaker_names

    eventpermset = getattr(request, 'eventpermset', set())
    has_eventperm = 'can_change_event_settings' in eventpermset or 'can_change_submissions' in eventpermset

    if (
        user.has_perm('base.update_talkquestion', event)
        or user.has_perm('base.orga_list_talkquestion', event)
        or is_admin_mode_active(request)
        or has_eventperm
    ):
        # Organizers and team members with appropriate permissions can see everything
        return event.talkquestions(manager='all_objects').filter(is_imported=False)

    if not user.is_anonymous and is_only_reviewer(user, event) and can_view_speaker_names(user, event):
        return event.talkquestions(manager='all_objects').filter(
            Q(is_visible_to_reviewers=True) | Q(target=TalkQuestionTarget.REVIEWER),
            active=True,
            is_imported=False,
        )

    # Now we are left with anonymous users or users with very limited permissions.
    # They can see all public (non-reviewer) talkquestions if they are already publicly
    # visible in the schedule. Otherwise, nothing.
    if user.has_perm('base.list_talkquestion', event):
        return event.talkquestions.all().filter(is_public=True, is_imported=False)
    return event.talkquestions.none()


def annotate_assigned(queryset, event, user):
    assigned = user.assigned_reviews.filter(event=event, pk=OuterRef('pk'))
    return queryset.annotate(is_assigned=Exists(Subquery(assigned)))


def get_reviewer_tracks(event, user):
    """Backward-compatible helper returning a set; empty set means unlimited."""
    allowed = get_allowed_tracks(event, user, reviewers_only=True)
    if allowed is None:
        return set()
    return allowed


def limit_for_reviewers(queryset, event, user, reviewer_tracks=None, add_assignments=False):
    if not (phase := event.active_review_phase):
        return event.submissions.none()
    queryset = queryset.exclude(speakers__in=[user])
    if reviewer_tracks is None:
        allowed = get_allowed_tracks(event, user, reviewers_only=True)
    else:
        allowed = reviewer_tracks if reviewer_tracks else None
    if add_assignments or phase.proposal_visibility == 'assigned':
        queryset = annotate_assigned(queryset, event, user)
    if phase.proposal_visibility == 'assigned':
        queryset = queryset.filter(is_assigned__gte=1)
    if allowed is not None:
        queryset = queryset.filter(track__in=allowed) if allowed else queryset.none()
    return queryset


def get_request_team(request):
    """Return the team behind a team API token request, or None for any other caller."""
    from eventyay.base.models.organizer import TeamAPIToken

    token = getattr(request, 'auth', None)
    return token.team if isinstance(token, TeamAPIToken) else None


def can_list_submissions(request, event):
    """Whether the caller may see non-public submission data, including team API tokens."""
    if request.user.has_perm('base.orga_list_submission', event):
        return True
    return get_request_team(request) is not None and 'can_change_submissions' in getattr(request, 'eventpermset', ())


def can_view_schedule_slots(request, event):
    """Whether slot rooms and times of the current schedule may be serialized for the caller.

    Featured sessions can be public before the schedule is, so being able to read a
    submission does not imply being able to read where and when it takes place.
    """
    if not request or not event:
        return False
    return can_list_submissions(request, event) or request.user.has_perm('base.list_schedule', event)


def can_see_stored_featured_speaker_flags(request, event):
    """Speaker managers see stored featured flags when the public setting hides them.

    Team API tokens authenticate as anonymous users. A token that can change
    submissions has the same access as a speaker manager for these flags.
    """
    if not request or not event:
        return False
    if request.user.has_perm('base.orga_list_speakerprofile', event):
        return True
    return get_request_team(request) is not None and 'can_change_submissions' in getattr(request, 'eventpermset', ())


def submissions_for_user(event, user, eventpermset=None, team=None):
    from eventyay.base.models import Submission
    from eventyay.talk_rules.agenda import can_view_wip_schedule

    # Team API tokens authenticate as AnonymousUser, so their rights arrive as a permission
    # set plus the token's team, whose track limits still apply.
    if user.is_anonymous and team is not None and eventpermset and 'can_change_submissions' in eventpermset:
        with scope(event=event):
            return apply_team_track_limit(event.submissions.all(), event, team)

    if not user.is_anonymous:
        if is_only_reviewer(user, event):
            return limit_for_reviewers(event.submissions.all(), event, user)
        if user.has_perm('base.orga_list_submission', event):
            queryset = event.submissions.all()
            return apply_track_limit(queryset, event, user)

    # Fall through: both anon users and users without permissions
    # get here, e.g. speakers or attendees.
    wip = event.wip_schedule
    if not user.is_anonymous and wip and can_view_wip_schedule(user, event):
        return Submission.objects.filter(
            pk__in=wip.talks.filter(submission__isnull=False).values_list('submission_id', flat=True)
        )

    if user.has_perm('base.list_schedule', event) and event.current_schedule:
        schedule = event.current_schedule
        return event.submissions.filter(
            pk__in=schedule.talks.filter(
                is_visible=True,
                submission__isnull=False,
            ).values_list('submission_id', flat=True)
        )

    if not event.private_testmode_talks_enabled and are_featured_submissions_visible(user, event):
        return accepted_featured_submissions(event)

    return event.submissions.none()


def accepted_featured_submissions(event):
    """Accepted featured sessions that may be public before a schedule is released."""
    from eventyay.base.models import SubmissionStates

    return event.submissions.filter(
        is_featured=True,
        state__in=SubmissionStates.accepted_states,
    )


def public_featured_speaker_profiles(event):
    """Featured speakers the public API may list before a schedule is public.

    The profile itself must be featured. An accepted session on this event qualifies
    the speaker whether or not that session is featured. A featured profile with no
    submissions on this event is included too. Removed profiles, speakers who are
    not marked featured, and profiles whose only proposals are unaccepted stay hidden.

    ``SpeakerProfile`` has no ``(event, user)`` uniqueness constraint, so exactly one
    qualifying profile is returned per speaker to keep codes unique for detail lookups.
    """
    from eventyay.base.models import SpeakerProfile, SubmissionStates

    accepted_on_event = Q(
        user__submissions__event=event,
        user__submissions__state__in=SubmissionStates.accepted_states,
    )
    qualifying = SpeakerProfile.objects.filter(
        event=event,
        is_featured=True,
        removed_at__isnull=True,
        user__isnull=False,
    ).filter(accepted_on_event | ~Q(user__submissions__event=event))
    first_per_speaker = (
        qualifying.filter(user_id=OuterRef('user_id'))
        .order_by(OrderBy(F('position'), nulls_last=True), 'pk')
        .values('pk')[:1]
    )
    return SpeakerProfile.objects.filter(
        pk__in=qualifying.filter(pk=Subquery(first_per_speaker)).values('pk'),
    ).order_by(
        OrderBy(F('position'), nulls_last=True),
        'user__fullname',
        'pk',
    )


@rules.predicate
def is_wip(user, obj):
    schedule = getattr(obj, 'schedule', None)
    if schedule is None and hasattr(obj, 'version') and hasattr(obj, 'event'):
        schedule = obj
    if schedule is None and hasattr(obj, 'current_schedule'):
        schedule = obj.current_schedule
    if schedule is None:
        return True
    return getattr(schedule, 'version', None) is None


@rules.predicate
def is_feedback_ready(user, obj):
    return obj.does_accept_feedback


@rules.predicate
def is_break(user, obj):
    return not obj.submission


@rules.predicate
def is_review_author(user, obj):
    return obj and obj.user == user


@rules.predicate
def is_comment_author(user, obj):
    return obj and obj.user == user


@rules.predicate
def submission_comments_active(user, obj):
    return obj.event.get_feature_flag('use_submission_comments')


def speaker_profiles_for_user(event, user, submissions=None):
    from eventyay.base.models import SpeakerProfile, User

    if submissions is not None:
        return SpeakerProfile.objects.filter(event=event, user__in=User.objects.filter(submissions__in=submissions))

    if (
        not user.is_anonymous
        and not is_only_reviewer(user, event)
        and user.has_perm('base.orga_list_speakerprofile', event)
    ):
        allowed_tracks = get_allowed_tracks(event, user)
        if allowed_tracks is None:
            # Organizers without track limits also see speakers with no sessions yet.
            return SpeakerProfile.objects.filter(event=event)

    submissions = submissions_for_user(event, user)
    return SpeakerProfile.objects.filter(event=event, user__in=User.objects.filter(submissions__in=submissions))


def get_reviewable_submissions(event, user, queryset=None):
    """Returns all submissions the user is permitted to review.

    Excludes submissions this user has submitted, and takes track team permissions,
    assignments and review phases into account. The result is ordered by review count.
    """
    from eventyay.base.models import SubmissionStates

    if queryset is None:
        queryset = event.submissions.filter(state=SubmissionStates.SUBMITTED)
    queryset = limit_for_reviewers(queryset, event, user, add_assignments=True)
    queryset = queryset.annotate(review_count=Count('reviews', distinct=True))
    # This is not randomised, because order_by("review_count", "?") sets all annotated
    # review_count values to 1.
    return queryset.order_by('-is_assigned', 'review_count')


def get_missing_reviews(event, user, ignore=None):
    from eventyay.base.models import SubmissionStates

    queryset = event.submissions.filter(state=SubmissionStates.SUBMITTED).exclude(reviews__user=user)
    if ignore:
        queryset = queryset.exclude(pk__in=ignore)
    return get_reviewable_submissions(event, user, queryset=queryset)
