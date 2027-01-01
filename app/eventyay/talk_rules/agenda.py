import rules
from django.db.models import F, OuterRef, Q, Subquery
from django.http import Http404
from django_scopes import scope

from eventyay.common.permissions import is_admin_mode_active

from .orga import can_view_speaker_names, enforces_hide_speaker_names
from .person import is_reviewer
from .submission import (
    are_featured_speakers_visible,
    are_featured_submissions_visible,
    is_speaker,
    orga_can_change_submissions,
)


def is_submission_visible_via_featured(user, submission):
    return bool(submission and submission.is_featured and are_featured_submissions_visible(user, submission.event))


def accepted_sessions_publicly_visible(event) -> bool:
    """Accepted sessions may appear publicly, independent of a released timetable.

    Private talk test mode always wins: anonymous visitors, JSON feeds, and
    speaker pages must not receive accepted sessions while it is on.
    Public talk test mode (``talks_testmode``) does not hide them.
    """
    if event is None or not hasattr(event, 'get_feature_flag'):
        event = getattr(event, 'event', None)
    if event is None or not hasattr(event, 'get_feature_flag'):
        return False
    if not event.get_feature_flag('show_accepted_publicly'):
        return False
    return not event.private_testmode_talks_enabled


def public_talk_visibility_q(event):
    """Slots a public timetable may include.

    A release sets ``is_visible`` only for confirmed talks. Before that, and
    after a speaker confirms a session that was already placed, accepted and
    confirmed sessions with a room and time stay on the public timetable.
    """
    # submission.py imports this module before SubmissionStates is defined.
    from eventyay.base.models.submission import SubmissionStates

    visibility = Q(is_visible=True)
    if accepted_sessions_publicly_visible(event):
        visibility |= Q(
            submission__state__in=SubmissionStates.accepted_states,
            start__isnull=False,
            room__isnull=False,
        )
    return visibility


def is_submission_visible_via_accepted(user, submission):
    if not submission or not accepted_sessions_publicly_visible(getattr(submission, 'event', None)):
        return False
    # submission.py imports this module before SubmissionStates is defined.
    from eventyay.base.models.submission import SubmissionStates

    return submission.state in SubmissionStates.accepted_states


def submission_belongs_to_public_featured_speaker(user, submission):
    """A featured speaker's session may be shown as coming soon before the agenda is public."""
    if not submission:
        return False
    event = submission.event
    if is_agenda_visible(user, event):
        return False
    if not are_featured_speakers_visible(user, event):
        return False
    # submission.py imports this module before SubmissionStates is defined.
    from eventyay.base.models.submission import SubmissionStates

    if submission.state not in SubmissionStates.accepted_states:
        return False
    return submission.speakers.filter(profiles__event=event, profiles__is_featured=True).exists()


def is_early_speakers_page_open(event) -> bool:
    """Whether the speakers page shows confirmed speakers ahead of the public schedule.

    A released schedule that is not public yet still counts as "before release".
    Private talk test mode always wins.
    """
    return bool(
        event.get_feature_flag('show_speakers_before_release')
        and not event.private_testmode_talks_enabled
        and not is_agenda_visible(None, event)
    )


def public_speaker_profile_order():
    """Which of a speaker's profiles public pages show: active first, then featured, then the oldest."""
    return (F('removed_at').asc(nulls_first=True), '-is_featured', 'pk')


def early_public_speaker_profiles(event):
    """Profiles listed on the speakers page before the schedule is public, one per speaker."""
    # These models import this module while they are being defined.
    from eventyay.base.models import SpeakerProfile, SubmissionStates, User

    confirmed = event.submissions.filter(state=SubmissionStates.CONFIRMED)
    active = SpeakerProfile.objects.filter(event=event, removed_at__isnull=True)
    shown_profile = active.filter(user=OuterRef('user')).order_by(*public_speaker_profile_order()).values('pk')[:1]
    return active.filter(user__in=User.objects.filter(submissions__in=confirmed), pk=Subquery(shown_profile))


def early_public_submissions(event):
    """Sessions whose pages are open through the early speakers page.

    Queryset counterpart of ``submission_belongs_to_early_public_speaker``.
    """
    # These models import this module while they are being defined.
    from eventyay.base.models import SpeakerProfile, SubmissionStates, User

    if not is_early_speakers_page_open(event):
        return event.submissions.none()
    active = SpeakerProfile.objects.filter(event=event, removed_at__isnull=True)
    speakers = User.objects.filter(pk__in=active.values('user'))
    return event.submissions.filter(
        state=SubmissionStates.CONFIRMED,
        pk__in=event.submissions.filter(speakers__in=speakers).values('pk'),
    )


def submission_belongs_to_early_public_speaker(submission) -> bool:
    """A confirmed session linked from the early speakers page, shown without date or room."""
    if not submission or not is_early_speakers_page_open(submission.event):
        return False
    # submission.py imports this module before SubmissionStates is defined.
    from eventyay.base.models.submission import SubmissionStates

    return (
        submission.state == SubmissionStates.CONFIRMED
        and submission.speakers.filter(
            profiles__event=submission.event,
            profiles__removed_at__isnull=True,
        ).exists()
    )


def is_submission_visible_via_schedule(user, submission):
    return bool(
        submission
        and is_agenda_visible(user, submission.event)
        and submission.slots.filter(schedule=submission.event.current_schedule, is_visible=True).exists()
    )


@rules.predicate
def can_view_wip_schedule(user, obj):
    """Organisers and reviewers with schedule access; never anonymous public visitors."""
    event = getattr(obj, 'event', None)
    if event is None and hasattr(obj, 'schedule'):
        event = obj.schedule.event
    if event is None and hasattr(obj, 'submission'):
        event = getattr(getattr(obj, 'submission', None), 'event', None)
    if not event or not user or user.is_anonymous:
        return False
    if orga_can_change_submissions(user, event):
        return True
    return bool(is_reviewer(user, event) and can_view_speaker_names(user, event))


WIP_AGENDA_URL_PATH = '/schedule/v/wip/'


def is_wip_agenda_url(path):
    return WIP_AGENDA_URL_PATH in (path or '')


def require_wip_schedule_access(request):
    if not can_view_wip_schedule(request.user, request.event):
        raise Http404()


def agenda_schedule_for_user(event, user, *, wip_preview=False):
    """Return the schedule backing an agenda page."""
    if wip_preview:
        return event.wip_schedule
    return event.current_schedule or event.wip_schedule


def filter_agenda_slots(qs, user, event, *, wip_preview=False, request=None):
    """Public slot rows for talk and speaker pages.

    The WIP preview keeps every slot. With this feature off, rows stay on the
    existing ``is_visible`` rule. With it on, room and time follow the public
    schedule, and a placed accepted session is included.
    """
    if wip_preview:
        return qs
    if not accepted_sessions_publicly_visible(event):
        if is_early_speakers_page_open(event) and not can_view_schedule(user, event):
            # Early speaker and session pages must not reveal dates or rooms.
            return qs.none()
        return qs.filter(is_visible=True)
    schedule = event.current_schedule or event.wip_schedule
    if not schedule_exposes_slot_times(user, event, schedule, request=request):
        return qs.none()
    return qs.filter(public_talk_visibility_q(event))


def wip_preview_build_data(user, event, schedule):
    """Whether ``build_data`` should bypass release visibility for this schedule."""
    return bool(schedule and not schedule.version and can_view_wip_schedule(user, event))


def can_access_schedule_widget(user, event, request=None):
    with scope(event=event):
        if event.private_testmode_talks_enabled:
            return can_view_private_testmode_schedule(user, event, request=request)
        return (
            user.has_perm('base.view_widget_schedule', event)
            or can_view_wip_schedule(user, event)
            or accepted_sessions_publicly_visible(event)
        )


def agenda_speaker_talks(event, user, *, speaker=None, speaker_code=None, wip_preview=False, request=None):
    schedule = agenda_schedule_for_user(event, user, wip_preview=wip_preview)
    if not schedule:
        from eventyay.base.models import TalkSlot

        return TalkSlot.objects.none()
    qs = schedule.talks.all()
    if speaker is not None:
        qs = qs.filter(submission__speakers=speaker)
    elif speaker_code is not None:
        qs = qs.filter(submission__speakers__code=speaker_code)
    return filter_agenda_slots(qs, user, event, wip_preview=wip_preview, request=request)


@rules.predicate
def is_agenda_visible(user, event):
    event = event.event
    return bool(
        event
        and event.talks_published
        and event.get_feature_flag('show_schedule')
        and event.current_schedule
        and not event.private_testmode_talks_enabled
    )


can_view_schedule = is_agenda_visible | orga_can_change_submissions | (is_reviewer & can_view_speaker_names)


@rules.predicate
def is_agenda_slot_visible(user, submission):
    """Whether the public may read a slot, which carries the date and room."""
    submission = getattr(submission, 'submission', submission)
    if not submission:
        return False
    return (
        is_submission_visible_via_schedule(user, submission)
        or is_submission_visible_via_featured(user, submission)
        or submission_belongs_to_public_featured_speaker(user, submission)
        or is_submission_visible_via_accepted(user, submission)
    )


@rules.predicate
def is_agenda_submission_visible(user, submission):
    submission = getattr(submission, 'submission', submission)
    return is_agenda_slot_visible(user, submission) or submission_belongs_to_early_public_speaker(submission)


@rules.predicate
def is_viewable_profile(user, profile):
    return is_speaker(profile.user, profile.event)


@rules.predicate
def is_pre_agenda_featured_public(user, event):
    """Featured speaker content is public before the full agenda is released."""
    event_obj = getattr(event, 'event', event)
    return bool(
        event_obj
        and are_featured_speakers_visible(user, event_obj)
        and not is_agenda_visible(user, event_obj)
    )


@rules.predicate
def is_featured_speaker_profile(user, profile):
    """Public featured-speaker pages follow the featured-speaker setting only.

    A speaker marked featured stays public whether or not their sessions are on a
    released schedule. Session publication is a separate setting.
    """
    if not profile or not profile.is_featured:
        return False
    event_obj = profile.event
    return bool(are_featured_speakers_visible(user, event_obj))


@rules.predicate
def speaker_has_public_featured_submissions(user, profile):
    """Speaker profiles stay public before schedule release when they have featured talks."""
    if not profile or not profile.user_id:
        return False
    return bool(pending_public_submission_codes_for_speaker(profile.event, user, profile.user.code))


@rules.predicate
def speaker_has_public_accepted_submissions(user, profile):
    """Speaker profiles stay public when show_accepted_publicly is enabled and they have accepted talks."""
    if not profile or not profile.user_id:
        return False
    event = getattr(profile, 'event', None)
    if not accepted_sessions_publicly_visible(event):
        return False
    # submission.py imports this module before SubmissionStates is defined.
    from eventyay.base.models.submission import SubmissionStates

    with scope(event=event):
        return profile.user.submissions.filter(
            event=event,
            state__in=SubmissionStates.accepted_states,
        ).exists()


@rules.predicate
def speaker_profile_visible_through_schedule(user, profile):
    event = profile.event
    with scope(event=event):
        if event.private_testmode_talks_enabled:
            return bool(
                (getattr(user, 'is_authenticated', False) and user.pk == profile.user_id)
                or (
                    is_viewable_profile(user, profile)
                    and can_view_private_testmode_schedule(user, event)
                    and can_view_private_testmode_speaker_names(user, event)
                )
            )
        return bool(is_viewable_profile(user, profile) and can_view_schedule(user, profile))


is_speaker_viewable = (
    speaker_profile_visible_through_schedule
    | is_featured_speaker_profile
    | speaker_has_public_featured_submissions
    | speaker_has_public_accepted_submissions
)


@rules.predicate
def has_public_featured_speakers(user, event):
    event = getattr(event, 'event', event)
    if not event or not are_featured_speakers_visible(user, event):
        return False
    from eventyay.base.models import SpeakerProfile

    return SpeakerProfile.objects.filter(event=event, is_featured=True).exists()


def can_view_public_schedule_sessions(user, event, schedule=None, request=None):
    """Whether real schedule times may be shown to the user."""
    event_obj = getattr(event, 'event', event)
    with scope(event=event_obj):
        if schedule is None:
            schedule = getattr(event_obj, 'current_schedule', None) or getattr(event_obj, 'wip_schedule', None)
        if not schedule:
            return False
        if event_obj.private_testmode_talks_enabled:
            return can_view_private_testmode_schedule(user, event_obj, request=request)
    return can_list_released_schedule_speakers(user, event_obj)


def can_view_private_testmode_schedule(user, event, request=None):
    """Whether the user may view schedule data hidden by private talk test mode."""
    event_obj = getattr(event, 'event', event)
    if not event_obj:
        return False
    with scope(event=event_obj):
        if not event_obj.private_testmode_talks_enabled:
            return False
        if request and not hasattr(request, 'session'):
            request = None
        if request and is_admin_mode_active(request):
            return True
        if getattr(user, 'admin_mode_active', False):
            return True
        return event_obj.user_can_view_talks(user, request=request)


def can_view_private_testmode_speaker_names(user, event, request=None):
    """Whether private-mode speaker identities are visible to this user."""
    event_obj = getattr(event, 'event', event)
    if not event_obj:
        return False
    if request and not hasattr(request, 'session'):
        request = None
    with scope(event=event_obj):
        if enforces_hide_speaker_names(user, event_obj):
            return False
        if request and is_admin_mode_active(request):
            return True
        if (
            request
            and getattr(user, 'is_authenticated', False)
            and user.has_active_staff_session(request.session.session_key)
        ):
            return True
        if getattr(user, 'is_administrator', False) or getattr(user, 'admin_mode_active', False):
            return True
        if not getattr(user, 'is_authenticated', False):
            return False
        permissions = user.get_permissions_for_event(event_obj)
        if 'can_change_submissions' in permissions:
            return True
        if 'is_reviewer' not in permissions:
            return False
        review_phase = event_obj.active_review_phase
        return bool(review_phase and review_phase.can_see_speaker_names)


def can_list_released_schedule_speakers(user, event, request=None):
    """Whether the released speakers overview is available.

    Public mode follows the public agenda gate. Private talk test mode allows
    users authorized to view private talks, but only when speaker-name privacy
    rules also permit them to see identities.
    """
    event_obj = getattr(event, 'event', event)
    if not event_obj:
        return False
    with scope(event=event_obj):
        if not event_obj.current_schedule or not event_obj.get_feature_flag('show_schedule'):
            return False
        if event_obj.private_testmode_talks_enabled:
            return bool(
                can_view_private_testmode_schedule(user, event_obj, request=request)
                and can_view_private_testmode_speaker_names(user, event_obj, request=request)
            )
        return is_agenda_visible(user, event_obj)


def can_open_speakers_page(user, event, request=None) -> bool:
    """Whether the speakers overview is open, through a public schedule or ahead of it."""
    event_obj = getattr(event, 'event', event)
    return can_list_released_schedule_speakers(user, event_obj, request=request) or is_early_speakers_page_open(
        event_obj
    )


def _speaker_profile_by_code(event, speaker_code, *, select_related=()):
    from eventyay.base.models import SpeakerProfile

    queryset = SpeakerProfile.objects.filter(event=event, user__code__iexact=speaker_code).order_by(
        *public_speaker_profile_order()
    )
    if select_related:
        queryset = queryset.select_related(*select_related)
    return queryset.first()


def public_speakers_list_available(user, event, request=None):
    """Whether the full public speakers overview may be shown."""
    event_obj = getattr(event, 'event', event)
    with scope(event=event_obj):
        if is_early_speakers_page_open(event_obj):
            return early_public_speaker_profiles(event_obj).exists()
        if not can_list_released_schedule_speakers(user, event_obj, request=request):
            return False
        return event_obj.speakers.exists()


def public_speakers_nav_available(user, event, request=None):
    """Whether the Speakers header tab may be shown.

    The speakers page follows a released public schedule, or the setting that
    opens it early. Featured speakers on the info page use their own setting
    and do not open this list.
    """
    return public_speakers_list_available(user, event, request=request)


def agenda_speakers_page_reachable(user, event, request=None):
    """Whether the speakers list view may run and show schedule-style redirects.

    A public released schedule opens the page, and so does the setting that
    opens it early. Otherwise the view may still run so it can redirect, as long
    as the schedule is meant to be public. Featured speakers do not open this
    page on their own.
    """
    event_obj = getattr(event, 'event', event)
    if not event_obj:
        return False
    with scope(event=event_obj):
        if is_early_speakers_page_open(event_obj):
            return True
        if not event_obj.get_feature_flag('show_schedule'):
            return False
        if can_list_released_schedule_speakers(user, event, request=request):
            return True
        return bool(event_obj.current_schedule or event_obj.talks_published)


def should_hide_public_speaker_sessions(user, event, *, wip_preview=False, request=None):
    if wip_preview:
        return False
    if event.private_testmode_talks_enabled:
        return not can_view_private_testmode_schedule(user, event, request=request)
    return not is_agenda_visible(user, event) and not accepted_sessions_publicly_visible(event)


def schedule_exposes_slot_times(user, event, schedule, *, preview=False, request=None) -> bool:
    """Whether a schedule response may include room and time assignments.

    Placed sessions keep those details when the timetable is published, and
    also before the first release while accepted sessions are public. After a
    release, an unpublished timetable stays coming soon: visitors see pending
    cards until the schedule is published. The embed widget has its own flag
    and must not unlock these times on the public schedule. The WIP preview
    URL passes ``preview=True``. Sessions that were never placed stay pending
    either way. Private talk test mode restricts these times to users with
    private-talk access.
    """
    if preview:
        return True
    if schedule is None:
        return False
    if event.private_testmode_talks_enabled:
        return can_view_private_testmode_schedule(user, event, request=request)
    if is_agenda_visible(user, event) or can_view_schedule(user, event):
        return True
    if not accepted_sessions_publicly_visible(event):
        return False
    # A release exists but the timetable is not published yet.
    return not bool(event.current_schedule)


def pending_public_submission_codes_for_speaker(event, user, speaker_code):
    """Submission codes that may appear as coming-soon for this speaker on public pages."""
    # submission.py imports this module before SubmissionStates is defined.
    from eventyay.base.models.submission import SubmissionStates

    profile = _speaker_profile_by_code(event, speaker_code, select_related=('user', 'event'))
    if not profile:
        return set()

    private_talks_visible = not event.private_testmode_talks_enabled or can_view_private_testmode_schedule(user, event)
    featured_speaker = private_talks_visible and profile.is_featured and are_featured_speakers_visible(user, event)
    early_speaker = private_talks_visible and profile.removed_at is None and is_early_speakers_page_open(event)
    codes = set()
    with scope(event=event):
        submissions = (
            event.submissions.filter(
                speakers__code__iexact=speaker_code,
                state__in=SubmissionStates.accepted_states,
            )
            .select_related('event')
        )
        for submission in submissions:
            if (
                featured_speaker
                or (early_speaker and submission.state == SubmissionStates.CONFIRMED)
                or is_submission_visible_via_accepted(user, submission)
                or is_submission_visible_via_featured(user, submission)
            ):
                codes.add(submission.code)
    return codes


def speaker_may_show_pending_sessions(user, event, speaker_code):
    profile = _speaker_profile_by_code(event, speaker_code)
    if not profile:
        return False
    private_talks_visible = not event.private_testmode_talks_enabled or can_view_private_testmode_schedule(user, event)
    if private_talks_visible and profile.is_featured and are_featured_speakers_visible(user, event):
        return True
    return bool(pending_public_submission_codes_for_speaker(event, user, speaker_code))


AGENDA_PAGES_WITHOUT_TALKS_PUBLISHED = frozenset(
    {
        'featured',
        'speakers',
        'speaker',
        'public-stars',
        'public-stars-json',
        'talk.detail',
        'talk.starrers',
        'feedback',
        'feedback.react',
        'feedback.public_action',
        'widget.messages',
    }
)

PUBLIC_ACCEPTED_SCHEDULE_URLS = frozenset(
    {
        'schedule',
        'schedule-nojs',
        'talks',
        'widget.data',
        'widget.data.legacy',
        'export.schedule.json',
    }
)


def agenda_page_allowed_without_talks_published(url_name, user, event, *, url_kwargs=None):
    if url_name in PUBLIC_ACCEPTED_SCHEDULE_URLS:
        if not accepted_sessions_publicly_visible(event):
            return False
        with scope(event=event):
            return bool(event.current_schedule)
    if url_name not in AGENDA_PAGES_WITHOUT_TALKS_PUBLISHED:
        return False
    if user is None:
        return False
    if url_name == 'speakers':
        return agenda_speakers_page_reachable(user, event)
    if url_name in ('public-stars', 'public-stars-json'):
        if event.private_testmode_talks_enabled:
            return False
        with scope(event=event):
            return bool(event.current_schedule)
    if url_name in ('talk.detail', 'talk.starrers', 'feedback', 'feedback.react', 'feedback.public_action'):
        slug = (url_kwargs or {}).get('slug')
        if not slug:
            return False
        with scope(event=event):
            submission = event.submissions.filter(code__iexact=slug).first()
        return bool(
            is_submission_visible_via_featured(user, submission)
            or submission_belongs_to_public_featured_speaker(user, submission)
            or submission_belongs_to_early_public_speaker(submission)
            or is_submission_visible_via_accepted(user, submission)
        )
    if url_name in ('speaker', 'widget.messages'):
        if url_name == 'speaker':
            code = (url_kwargs or {}).get('code')
            if not code:
                return False
            profile = _speaker_profile_by_code(event, code)
            return bool(profile and is_speaker_viewable(user, profile))
        return (
            has_public_featured_speakers(user, event)
            or can_open_speakers_page(user, event)
        )
    return are_featured_submissions_visible(user, event)


@rules.predicate
def is_widget_always_visible(user, event):
    return event.get_feature_flag('show_widget_if_not_public')


is_widget_visible = is_agenda_visible | is_widget_always_visible


@rules.predicate
def event_uses_feedback(user, event):
    event = getattr(event, 'event', event)
    return event and event.get_feature_flag('use_feedback')
