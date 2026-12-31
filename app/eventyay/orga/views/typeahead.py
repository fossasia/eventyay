import json
from contextlib import suppress

from django.conf import settings
from django.db.models import Exists, OuterRef, Q
from django.http import JsonResponse
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext_lazy as _n
from django_scopes import scopes_disabled

from eventyay.base.models import Organizer, SpeakerProfile, Submission, Team, User


def serialize_user(user):
    base_path = settings.TALK_BASE_PATH
    return {
        'type': 'user',
        'name': str(user),
        'url': f'{base_path}/orga/me',
    }


def serialize_orga(orga):
    return {
        'type': 'organizer',
        'name': str(orga.name),
        'url': orga.orga_urls.base,
    }


def serialize_event(event):
    return {
        'type': 'event',
        'name': str(event.name),
        'url': event.orga_urls.base,
        'organizer': str(event.organizer.name),
        'date_range': event.get_date_range_display(),
    }


def serialize_submission(submission):
    return {
        'type': 'submission',
        'name': _n('Session', 'Sessions', 1) + f' {submission.title}',
        'url': submission.orga_urls.base,
        'event': str(submission.event.name),
    }


def serialize_speaker(speaker):
    return {
        'type': 'speaker',
        'name': _n('Speaker', 'Speakers', 1) + f' {speaker.get_display_name()}',
        'url': speaker.orga_urls.base,
        'event': str(speaker.event.name),
    }


def serialize_admin_user(user):
    return {
        'type': 'user.admin',
        'name': _('User') + f' {user.get_display_name()}',
        'email': user.email,
        'url': user.orga_urls.admin,
    }


@scopes_disabled()
def nav_typeahead(request):
    organizer_param = (request.GET.get('organizer') or '').strip()
    organizer_id = None
    if organizer_param:
        with suppress(ValueError):
            organizer_id = int(organizer_param)
    query = json.dumps(str(request.GET.get('query', '')))[1:-1]
    page = 1
    with suppress(ValueError):
        page = int(request.GET.get('page', '1'))

    qs_events = (
        request.user.get_events_with_any_permission()
        .filter(
            Q(name__icontains=query)
            | Q(slug__icontains=query)
            | Q(organizer__name__icontains=query)
            | Q(organizer__slug__icontains=query)
        )
        .order_by('-date_from')
    )
    if organizer_param:
        if organizer_id is not None:
            qs_events = qs_events.filter(organizer_id=organizer_id)
        else:
            qs_events = qs_events.none()

    show_user = (
        not query
        or (request.user.email and query.lower() in request.user.email.lower())
        or (request.user.fullname and query.lower() in request.user.fullname.lower())
    )

    qs_orga = Organizer.objects.filter(pk__in=request.user.teams.values_list('organizer', flat=True))
    if query:
        if organizer_id is not None and show_user:
            qs_orga = qs_orga.filter(Q(name__icontains=query) | Q(slug__icontains=query) | Q(pk=organizer_id))
        else:
            qs_orga = qs_orga.filter(Q(name__icontains=query) | Q(slug__icontains=query))

    organizer = qs_orga.filter(pk=organizer_id).first() if organizer_id is not None else None

    qs_submissions = Submission.objects.none()
    qs_speakers = SpeakerProfile.objects.none()
    if query and len(query) >= 3:
        full_events = request.user.get_events_with_permission('can_change_submissions', request=request)
        submission_search_q = Q(title__icontains=query) | Q(code__istartswith=query)
        speaker_non_email_search_q = (
            Q(display_name__icontains=query)
            | Q(user__fullname__icontains=query)
            | Q(user__code__istartswith=query)
        )
        speaker_email_search_q = Q(user__email__iexact=query)
        applicable_teams = Team.objects.filter(
            Q(all_events=True) | Q(all_events=False, limit_events=OuterRef('pk')),
            Q(is_reviewer=True) | Q(can_change_submissions=True),
            organizer=OuterRef('organizer'),
            members=request.user,
        )
        visible_speaker_event_ids = (
            full_events.annotate(
                has_talk_team=Exists(applicable_teams),
                has_non_hiding_team=Exists(applicable_teams.filter(force_hide_speaker_names=False)),
            )
            .filter(Q(has_talk_team=False) | Q(has_non_hiding_team=True))
            .values('pk')
        )
        email_visible_speaker_event_ids = (
            full_events.annotate(
                has_talk_team=Exists(applicable_teams),
                has_email_visible_team=Exists(
                    applicable_teams.filter(
                        force_hide_speaker_names=False,
                        force_hide_speaker_emails=False,
                    )
                ),
            )
            .filter(Q(has_talk_team=False) | Q(has_email_visible_team=True))
            .values('pk')
        )
        speaker_search_filter = Q(speaker_non_email_search_q, event_id__in=visible_speaker_event_ids) | Q(
            speaker_email_search_q, event_id__in=email_visible_speaker_event_ids
        )
        if request.user.has_active_staff_session(request.session.session_key):
            qs_submissions = Submission.objects.filter(
                submission_search_q,
                event__in=full_events,
            ).order_by()

            qs_speakers = (
                SpeakerProfile.objects.filter(speaker_search_filter)
                .annotate(
                    # We need this subquery to filter out profiles without submissions.
                    has_submission=Exists(
                        Submission.objects.filter(event=OuterRef('event'), speakers__in=OuterRef('user'))
                    )
                )
                .filter(
                    has_submission=True,
                )
                .order_by()
            )
        else:
            submission_base_qs = Submission.objects.filter(event__in=full_events)
            if not getattr(request.user, 'admin_mode_active', False):
                # Batch talk-team and track-limit checks via correlated Exists so non-staff
                # searches stay constant-query regardless of how many events the user can access.
                submission_teams = Team.objects.filter(
                    Q(all_events=True) | Q(all_events=False, limit_events=OuterRef('event_id')),
                    Q(is_reviewer=True) | Q(can_change_submissions=True),
                    organizer_id=OuterRef('event__organizer_id'),
                    members=request.user,
                )
                submission_base_qs = submission_base_qs.annotate(
                    has_talk_team=Exists(submission_teams),
                    has_unlimited_team=Exists(submission_teams.filter(limit_tracks__isnull=True)),
                    has_allowed_track=Exists(
                        submission_teams.filter(
                            limit_tracks=OuterRef('track_id'),
                            limit_tracks__event_id=OuterRef('event_id'),
                        )
                    ),
                ).filter(Q(has_talk_team=False) | Q(has_unlimited_team=True) | Q(has_allowed_track=True))

            qs_submissions = submission_base_qs.filter(submission_search_q).order_by()
            qs_speakers = (
                SpeakerProfile.objects.filter(speaker_search_filter)
                .annotate(
                    # Filter out profiles without a submission visible to this user.
                    has_submission=Exists(
                        submission_base_qs.filter(
                            event_id=OuterRef('event_id'),
                            speakers=OuterRef('user_id'),
                        )
                    )
                )
                .filter(has_submission=True)
                .order_by()
            )

    qs_users = User.objects.none()
    if query and request.user.is_administrator:
        qs_users = (
            User.objects.filter(
                Q(fullname__icontains=query) | Q(email__icontains=query) | Q(code__istartswith=query)
            ).order_by('email')
            if query
            else User.objects.none()
        )

    pagesize = 20
    offset = (page - 1) * pagesize
    results = (
        ([serialize_user(request.user)] if show_user else [])
        + [serialize_orga(e) for e in qs_orga[offset : offset + (pagesize if query else 5)]]
        + [
            serialize_event(e)
            for e in qs_events.select_related('organizer')[offset : offset + (pagesize if query else 5)]
        ]
        + [
            serialize_submission(e)
            for e in qs_submissions.select_related('event', 'event__organizer')[
                offset : offset + (pagesize if query else 5)
            ]
        ]
        + [serialize_admin_user(e) for e in qs_users[offset : offset + (pagesize if query else 5)]]
        + [
            serialize_speaker(e)
            for e in qs_speakers.select_related('event', 'event__organizer', 'user')[
                offset : offset + (pagesize if query else 5)
            ]
        ]
    )

    if show_user and organizer:
        current_organizer = serialize_orga(organizer)
        if current_organizer in results:
            results.remove(current_organizer)
        results.insert(1, current_organizer)

    total = qs_orga.count() + qs_events.count() + qs_submissions.count() + qs_users.count() + qs_speakers.count()
    doc = {'results': results, 'pagination': {'more': total >= (offset + pagesize)}}
    return JsonResponse(doc)
