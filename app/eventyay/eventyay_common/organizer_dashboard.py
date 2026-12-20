"""Overview context for the organizer dashboard (onboarding + data-rich)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from typing import Any, TypedDict

from django.db.models import Count, Exists, OuterRef, Q, Sum
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.timesince import timesince
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django_scopes import scopes_disabled

from eventyay.base.models import (
    Device,
    Event,
    LogEntry,
    Order,
    OrderPayment,
    OrderRefund,
    QueuedMail,
    ReviewPhase,
    Schedule,
    Submission,
    SubmissionStates,
    TalkSlot,
    Team,
    Track,
)
from eventyay.base.models.orders import CancellationRequest
from eventyay.base.templatetags.money import money_filter
from eventyay.common.permissions import is_admin_mode_active
from eventyay.eventyay_common.navigation import get_organizer_navigation
from eventyay.multidomain.urlreverse import build_absolute_uri


MAX_VISIBLE_ACTION_EVENTS = 4


def _action_events_anchor(title: str) -> str:
    slug = ''.join(ch.lower() if ch.isalnum() else '-' for ch in title)
    return 'od-events-' + '-'.join(part for part in slug.split('-') if part)


class ActionEventItem(TypedDict):
    name: str
    count: int
    count_label: str
    url: str


class ActionLink(TypedDict):
    label: str
    url: str


EventStatus = TypedDict('EventStatus', {'label': str, 'class': str})


class ActionRequiredCard(TypedDict, total=False):
    title: str
    count: int
    description: str
    icon: str
    tone: str
    url: str
    cta: str
    affected_events: list[ActionEventItem]
    visible_events: list[ActionEventItem]
    overflow_events: list[ActionEventItem]
    overflow_events_count: int
    events_anchor: str
    action_links: list[ActionLink]


def _is_hubspot_nav_item(item: Mapping[str, object]) -> bool:
    url = str(item.get('url', ''))
    label = str(item.get('label', '')).lower()
    return 'hubspot' in url or label == 'hubspot'


def _is_social_media_nav_item(item: Mapping[str, object]) -> bool:
    url = str(item.get('url', ''))
    label = str(item.get('label', '')).lower()
    return 'socialmedia' in url or 'social_media' in url or 'social-media' in url or label == 'social media accounts'


def _event_status(event: Event, now) -> EventStatus:
    end = event.date_to or event.date_from
    if not event.live:
        return {'label': _('Draft'), 'class': 'draft'}
    if end and end < now:
        return {'label': _('Past'), 'class': 'past'}
    if event.date_from and event.date_from > now:
        return {'label': _('Upcoming'), 'class': 'upcoming'}
    return {'label': _('Live'), 'class': 'live'}


def _plugin_tool_urls(request) -> tuple[str | None, str | None]:
    hubspot_url = None
    social_url = None
    try:
        nav = get_organizer_navigation(request)
    except (AttributeError, TypeError, ValueError):
        return None, None
    for item in nav:
        for child in item.get('children') or []:
            if hubspot_url is None and _is_hubspot_nav_item(child):
                hubspot_url = child.get('url')
            if social_url is None and _is_social_media_nav_item(child):
                social_url = child.get('url')
        if hubspot_url is None and _is_hubspot_nav_item(item):
            hubspot_url = item.get('url')
        if social_url is None and _is_social_media_nav_item(item):
            social_url = item.get('url')
    return hubspot_url, social_url


def build_event_action_card(
    *,
    title: str,
    description: str,
    icon: str,
    tone: str,
    counts_by_event: Mapping[int, int],
    events_by_id: Mapping[int, Event],
    url_builder: Callable[[Event], str],
    item_label_builder: Callable[[int], str],
    cta: str,
    multi_cta: str | None = None,
    multi_url: str | None = None,
) -> ActionRequiredCard | None:
    """Build a single action-required card with per-event counts and direct links."""
    affected_events: list[ActionEventItem] = []
    for event_id, item_count in counts_by_event.items():
        if item_count <= 0:
            continue
        event = events_by_id.get(event_id)
        if event is None:
            continue
        affected_events.append(
            {
                'name': str(event.name),
                'count': item_count,
                'count_label': item_label_builder(item_count),
                'url': url_builder(event),
            }
        )

    if not affected_events:
        return None

    affected_events.sort(key=lambda item: (-item['count'], item['name'].lower()))
    total_count = sum(item['count'] for item in affected_events)
    visible_events = affected_events[:MAX_VISIBLE_ACTION_EVENTS]
    overflow_events = affected_events[MAX_VISIBLE_ACTION_EVENTS:]
    events_anchor = _action_events_anchor(title)

    if len(affected_events) == 1:
        card_url = affected_events[0]['url']
        card_cta = cta
    elif multi_url and multi_cta:
        card_url = multi_url
        card_cta = multi_cta
    else:
        # Keep every affected event reachable from the card overview.
        card_url = f'#{events_anchor}'
        card_cta = _('Choose an event')

    return {
        'title': title,
        'count': total_count,
        'description': description,
        'icon': icon,
        'tone': tone,
        'url': card_url,
        'cta': card_cta,
        'affected_events': affected_events,
        'visible_events': visible_events,
        'overflow_events': overflow_events,
        'overflow_events_count': len(overflow_events),
        'events_anchor': events_anchor,
    }


TeamLimitEntry = tuple[Team, set[int], list[Track]]


def _team_allowed_track_ids(
    *,
    event_id: int,
    team_limits: Sequence[TeamLimitEntry],
    reviewers_only: bool = False,
    managers_only: bool = False,
) -> set[int] | None:
    """Return allowed track IDs for an event from prefetched teams, or None if unlimited."""
    applicable = [
        (team, tracks)
        for team, limit_event_ids, tracks in team_limits
        if (team.all_events or event_id in limit_event_ids)
        and (
            team.is_reviewer
            if reviewers_only
            else (
                team.can_change_submissions
                if managers_only
                else (team.is_reviewer or team.can_change_submissions)
            )
        )
    ]
    if not applicable:
        return set()
    if any(not tracks for _, tracks in applicable):
        return None
    return {
        track.pk
        for _, tracks in applicable
        for track in tracks
        if track.event_id == event_id
    }


def _load_team_limits(organizer, user) -> tuple[list[Team], list[TeamLimitEntry]]:
    """Fetch user teams for an organizer along with event and track limits."""
    with scopes_disabled():
        user_teams = list(
            Team.objects.filter(organizer=organizer, members=user).prefetch_related(
                'limit_events', 'limit_tracks'
            )
        )
        team_limits: list[TeamLimitEntry] = [
            (
                team,
                {ev.pk for ev in team.limit_events.all()},
                list(team.limit_tracks.all()),
            )
            for team in user_teams
        ]
    return user_teams, team_limits


def _warm_event_permission_cache(
    user,
    events: Sequence[Event],
    team_limits: Sequence[TeamLimitEntry],
) -> None:
    """Populate user.event_permission_cache from prefetched organizer teams."""
    cache = getattr(user, 'event_permission_cache', None)
    if not isinstance(cache, dict):
        return
    for event in events:
        if event.pk in cache:
            continue
        perms: set[str] = set()
        for team, limit_event_ids, _tracks in team_limits:
            if team.all_events or event.pk in limit_event_ids:
                perms |= team.permission_set()
        cache[event.pk] = perms


def build_event_action_cards(
    *,
    request,
    organizer,
    full_events: Sequence[Event],
    events_by_id: Mapping[int, Event],
    events_url: str,
    change_order_event_ids: Sequence[int],
    settings_event_ids: Sequence[int],
    proposal_event_ids: Sequence[int],
    reviewer_event_ids: Sequence[int],
    team_limits: Sequence[TeamLimitEntry] | None = None,
    manage_mail_event_ids: Sequence[int] | None = None,
    view_order_event_ids: Sequence[int] | None = None,
) -> list[ActionRequiredCard]:
    """Build event-scoped actionable cards using batched cross-event queries."""
    slug = organizer.slug
    admin_mode = is_admin_mode_active(request)
    cards: list[ActionRequiredCard] = []

    change_order_id_set = set(change_order_event_ids)
    view_order_id_set = set(view_order_event_ids or ()) | change_order_id_set
    settings_id_set = set(settings_event_ids)
    proposal_id_set = set(proposal_event_ids)
    reviewer_id_set = set(reviewer_event_ids)

    if team_limits is None:
        if not admin_mode and (proposal_id_set or reviewer_id_set or manage_mail_event_ids is None):
            user_teams, team_limits = _load_team_limits(organizer, request.user)
            if user_teams:
                _warm_event_permission_cache(request.user, full_events, team_limits)
        else:
            team_limits = []

    def append_if_present(card: ActionRequiredCard | None) -> None:
        if card is not None:
            cards.append(card)

    def orders_url(event: Event, status_filter: str) -> str:
        base_url = reverse(
            'control:event.orders',
            kwargs={'organizer': slug, 'event': event.slug},
        )
        return f'{base_url}?status={status_filter}'

    approval_counts: dict[int, int] = {}
    refund_counts: dict[int, int] = {}
    cancellation_counts: dict[int, int] = {}
    overpaid_counts: dict[int, int] = {}
    pending_paid_counts: dict[int, int] = {}
    review_counts: dict[int, int] = {}
    review_urls: dict[int, str] = {}
    unconfirmed_counts: dict[int, int] = {}
    unscheduled_counts: dict[int, int] = {}
    pending_mail_counts: dict[int, int] = {}
    draft_counts: dict[int, int] = {}
    has_past_draft = False
    has_uneditable_draft = False
    now = timezone.now()

    change_order_ids: list[int] = []
    view_order_ids: list[int] = []
    proposal_ids: list[int] = []
    reviewer_ids: list[int] = []
    mail_ids: list[int] = (
        list(manage_mail_event_ids)
        if manage_mail_event_ids is not None
        else []
    )
    mail_id_set = set(mail_ids)

    for event in full_events:
        eid = event.pk
        if not event.live:
            if eid in settings_id_set:
                draft_counts[eid] = 1
                end = event.date_to or event.date_from
                if not getattr(event, 'has_subevents', False) and end and end < now:
                    has_past_draft = True
            else:
                has_uneditable_draft = True
        if eid in view_order_id_set:
            view_order_ids.append(eid)
        if eid in change_order_id_set:
            change_order_ids.append(eid)
        if eid in proposal_id_set:
            proposal_ids.append(eid)
        if eid in reviewer_id_set:
            reviewer_ids.append(eid)
        if manage_mail_event_ids is None and (
            admin_mode
            or (
                request.user.has_perm('base.list_queuedmail', event)
                and request.user.has_perm('base.send_queuedmail', event)
            )
        ):
            mail_ids.append(eid)
            mail_id_set.add(eid)

    talk_ids = list(dict.fromkeys([*proposal_ids, *reviewer_ids]))

    with scopes_disabled():
        if view_order_ids:
            for row in (
                Order.objects.filter(
                    event_id__in=view_order_ids,
                    status=Order.STATUS_PENDING,
                    require_approval=True,
                )
                .values('event_id')
                .annotate(total=Count('pk'))
            ):
                if row['total']:
                    approval_counts[row['event_id']] = row['total']

        if change_order_ids:
            annotated_orders = Order.annotate_overpayments(
                Order.objects.filter(event_id__in=change_order_ids),
                refunds=False,
                results=False,
                sums=True,
            )
            for row in (
                annotated_orders.filter(
                    Q(~Q(status=Order.STATUS_CANCELED) & Q(pending_sum_t__lt=0))
                    | Q(Q(status=Order.STATUS_CANCELED) & Q(pending_sum_rc__lt=0))
                )
                .values('event_id')
                .annotate(total=Count('pk'))
            ):
                if row['total']:
                    overpaid_counts[row['event_id']] = row['total']

            for row in (
                annotated_orders.filter(
                    status__in=(Order.STATUS_EXPIRED, Order.STATUS_PENDING),
                    pending_sum_t__lte=0,
                    require_approval=False,
                )
                .values('event_id')
                .annotate(total=Count('pk'))
            ):
                if row['total']:
                    pending_paid_counts[row['event_id']] = row['total']

            for row in (
                OrderRefund.objects.filter(
                    order__event_id__in=change_order_ids,
                    state__in=(
                        OrderRefund.REFUND_STATE_CREATED,
                        OrderRefund.REFUND_STATE_TRANSIT,
                        OrderRefund.REFUND_STATE_EXTERNAL,
                    ),
                )
                .values('order__event_id')
                .annotate(total=Count('pk'))
            ):
                if row['total']:
                    refund_counts[row['order__event_id']] = row['total']

            for row in (
                CancellationRequest.objects.filter(order__event_id__in=change_order_ids)
                .values('order__event_id')
                .annotate(total=Count('pk'))
            ):
                if row['total']:
                    cancellation_counts[row['order__event_id']] = row['total']

        if talk_ids:
            active_phase_by_event: dict[int, tuple[bool, str]] = {}
            for row in (
                ReviewPhase.objects.filter(event_id__in=talk_ids, is_active=True)
                .order_by('event_id', 'position', 'pk')
                .values('event_id', 'can_review', 'proposal_visibility')
            ):
                active_phase_by_event.setdefault(
                    row['event_id'],
                    (bool(row['can_review']), row['proposal_visibility']),
                )

            manager_tracks_by_event = {
                eid: (
                    None
                    if admin_mode
                    else _team_allowed_track_ids(
                        event_id=eid,
                        team_limits=team_limits,
                        managers_only=True,
                    )
                )
                for eid in proposal_ids
            }

            manager_review_pks: dict[int, set[int]] = {}
            mgr_q = Q()
            for eid in proposal_ids:
                tracks = manager_tracks_by_event[eid]
                if tracks is None:
                    mgr_q |= Q(event_id=eid)
                elif tracks:
                    mgr_q |= Q(event_id=eid, track_id__in=tracks)
            if mgr_q:
                for eid, sub_id in (
                    Submission.objects.filter(
                        state=SubmissionStates.SUBMITTED,
                        reviews__isnull=True,
                    )
                    .filter(mgr_q)
                    .values_list('event_id', 'pk')
                ):
                    manager_review_pks.setdefault(eid, set()).add(sub_id)

            reviewer_or_manager_event_ids = {
                eid
                for team, limit_event_ids, _tracks in team_limits
                if team.is_reviewer or team.can_change_submissions
                for eid in (events_by_id if team.all_events else limit_event_ids)
                if eid in events_by_id
            }

            reviewer_review_pks: dict[int, set[int]] = {}
            rev_q = Q()
            for eid in talk_ids:
                if eid not in active_phase_by_event:
                    continue
                can_list = admin_mode or (eid in reviewer_or_manager_event_ids)
                can_review, visibility = active_phase_by_event[eid]
                if eid in reviewer_id_set and can_review and can_list:
                    rev_tracks = (
                        None
                        if admin_mode
                        else _team_allowed_track_ids(
                            event_id=eid,
                            team_limits=team_limits,
                            reviewers_only=True,
                        )
                    )
                    if rev_tracks is not None and not rev_tracks:
                        continue
                    event_rev_q = Q(event_id=eid)
                    if visibility == 'assigned':
                        event_rev_q &= Exists(
                            Submission.assigned_reviewers.through.objects.filter(
                                submission_id=OuterRef('pk'),
                                user_id=request.user.pk,
                            )
                        )
                    if rev_tracks is not None:
                        event_rev_q &= Q(track_id__in=rev_tracks)
                    rev_q |= event_rev_q

            if rev_q:
                for eid, sub_id in (
                    Submission.objects.filter(state=SubmissionStates.SUBMITTED)
                    .filter(rev_q)
                    .exclude(speakers=request.user)
                    .exclude(reviews__user=request.user)
                    .values_list('event_id', 'pk')
                ):
                    reviewer_review_pks.setdefault(eid, set()).add(sub_id)

            for eid in talk_ids:
                rev_pks = reviewer_review_pks.get(eid, set())
                mgr_pks = manager_review_pks.get(eid, set())
                combined_pks = rev_pks | mgr_pks
                if not combined_pks:
                    continue
                event_obj = events_by_id[eid]
                review_counts[eid] = len(combined_pks)
                can_open_reviews = admin_mode or eid in reviewer_or_manager_event_ids
                extra_manager_pks = mgr_pks - rev_pks
                if rev_pks and extra_manager_pks:
                    review_urls[eid] = f'{event_obj.orga_urls.reviews}?state=submitted&pending_reviews=1'
                elif rev_pks:
                    review_urls[eid] = f'{event_obj.orga_urls.reviews}?state=submitted&missing_reviews=1'
                elif can_open_reviews and eid in active_phase_by_event:
                    review_urls[eid] = f'{event_obj.orga_urls.reviews}?state=submitted&review-count=0,0'
                else:
                    review_urls[eid] = f'{event_obj.orga_urls.submissions}?state=submitted&unreviewed=1'

            if proposal_ids:
                acc_q = Q()
                sched_q = Q()
                sched_event_ids: list[int] = []
                for eid in proposal_ids:
                    event_obj = events_by_id[eid]
                    tracks = manager_tracks_by_event[eid]
                    if tracks is not None and not tracks:
                        continue
                    track_q = Q(event_id=eid) if tracks is None else Q(event_id=eid, track_id__in=tracks)
                    if admin_mode or request.user.has_perm('base.orga_update_submission', event_obj):
                        acc_q |= track_q
                    if admin_mode or request.user.has_perm('base.release_schedule', event_obj):
                        sched_q |= track_q
                        sched_event_ids.append(eid)

                if acc_q:
                    for row in (
                        Submission.objects.filter(state=SubmissionStates.ACCEPTED)
                        .filter(acc_q)
                        .values('event_id')
                        .annotate(total=Count('pk'))
                    ):
                        if row['total']:
                            unconfirmed_counts[row['event_id']] = row['total']

                if sched_q:
                    wip_schedule_ids_by_event: dict[int, int] = {}
                    for eid, sched_id in (
                        Schedule.objects.filter(
                            event_id__in=sched_event_ids,
                            version__isnull=True,
                        )
                        .order_by('event_id', '-published', 'pk')
                        .values_list('event_id', 'pk')
                    ):
                        wip_schedule_ids_by_event.setdefault(eid, sched_id)

                    wip_schedule_ids = list(wip_schedule_ids_by_event.values())
                    has_visible_slot = TalkSlot.objects.filter(
                        schedule_id__in=wip_schedule_ids,
                        schedule__event_id=OuterRef('event_id'),
                        is_visible=True,
                        submission_id=OuterRef('pk'),
                    )
                    has_unplaced_slot = has_visible_slot.filter(
                        Q(start__isnull=True) | Q(room__isnull=True)
                    )
                    for row in (
                        Submission.objects.filter(state=SubmissionStates.CONFIRMED)
                        .filter(sched_q)
                        .filter(Exists(has_unplaced_slot) | ~Exists(has_visible_slot))
                        .values('event_id')
                        .annotate(total=Count('pk'))
                    ):
                        if row['total']:
                            unscheduled_counts[row['event_id']] = row['total']

        if mail_id_set:
            for row in (
                QueuedMail.objects.filter(
                    event_id__in=mail_id_set,
                    sent__isnull=True,
                    is_draft=False,
                    is_system_notice=False,
                )
                .values('event_id')
                .annotate(total=Count('pk'))
            ):
                if row['total']:
                    pending_mail_counts[row['event_id']] = row['total']

    append_if_present(
        build_event_action_card(
            title=_('Orders need approval'),
            description=_('Approve or deny pending ticket orders.'),
            icon='shopping-cart',
            tone='warning',
            counts_by_event=approval_counts,
            events_by_id=events_by_id,
            url_builder=lambda e: orders_url(e, 'pa'),
            item_label_builder=lambda c: ngettext(
                '%(count)d pending order', '%(count)d pending orders', c
            )
            % {'count': c},
            cta=_('Review Orders'),
        )
    )

    append_if_present(
        build_event_action_card(
            title=_('Pending refunds'),
            description=_('Process or complete open order refunds.'),
            icon='undo',
            tone='danger',
            counts_by_event=refund_counts,
            events_by_id=events_by_id,
            url_builder=lambda e: reverse(
                'control:event.orders.refunds',
                kwargs={'organizer': slug, 'event': e.slug},
            ),
            item_label_builder=lambda c: ngettext(
                '%(count)d pending refund', '%(count)d pending refunds', c
            )
            % {'count': c},
            cta=_('Process Refunds'),
        )
    )

    append_if_present(
        build_event_action_card(
            title=_('Cancellation requests'),
            description=_('Review attendee requests to cancel orders.'),
            icon='ban',
            tone='warning',
            counts_by_event=cancellation_counts,
            events_by_id=events_by_id,
            url_builder=lambda e: orders_url(e, 'rc'),
            item_label_builder=lambda c: ngettext(
                '%(count)d request', '%(count)d requests', c
            )
            % {'count': c},
            cta=_('Review Requests'),
        )
    )

    append_if_present(
        build_event_action_card(
            title=_('Overpaid orders'),
            description=_('Review overpaid orders and issue refunds if needed.'),
            icon='credit-card',
            tone='warning',
            counts_by_event=overpaid_counts,
            events_by_id=events_by_id,
            url_builder=lambda e: orders_url(e, 'overpaid'),
            item_label_builder=lambda c: ngettext(
                '%(count)d overpaid order', '%(count)d overpaid orders', c
            )
            % {'count': c},
            cta=_('Review Overpaid'),
        )
    )

    append_if_present(
        build_event_action_card(
            title=_('Fully paid pending orders'),
            description=_('Orders paid in full but not marked paid (check quota).'),
            icon='exclamation-circle',
            tone='danger',
            counts_by_event=pending_paid_counts,
            events_by_id=events_by_id,
            url_builder=lambda e: orders_url(e, 'pendingpaid'),
            item_label_builder=lambda c: ngettext(
                '%(count)d order', '%(count)d orders', c
            )
            % {'count': c},
            cta=_('Review Orders'),
        )
    )

    append_if_present(
        build_event_action_card(
            title=_('Proposals requiring review'),
            description=_('Review submitted proposals awaiting evaluation.'),
            icon='star-half-o',
            tone='info',
            counts_by_event=review_counts,
            events_by_id=events_by_id,
            url_builder=lambda e: review_urls.get(e.pk, f'{e.orga_urls.submissions}?state=submitted'),
            item_label_builder=lambda c: ngettext(
                '%(count)d proposal', '%(count)d proposals', c
            )
            % {'count': c},
            cta=_('Review Proposals'),
        )
    )

    append_if_present(
        build_event_action_card(
            title=_('Sessions requiring confirmation'),
            description=_('Follow up on accepted sessions awaiting speaker confirmation.'),
            icon='exclamation-triangle',
            tone='danger',
            counts_by_event=unconfirmed_counts,
            events_by_id=events_by_id,
            url_builder=lambda e: f'{e.orga_urls.submissions}?state=accepted',
            item_label_builder=lambda c: ngettext(
                '%(count)d unconfirmed', '%(count)d unconfirmed', c
            )
            % {'count': c},
            cta=_('Confirm Speakers'),
        )
    )

    append_if_present(
        build_event_action_card(
            title=_('Unscheduled sessions'),
            description=_('Assign confirmed sessions to a room and time slot.'),
            icon='calendar-times-o',
            tone='warning',
            counts_by_event=unscheduled_counts,
            events_by_id=events_by_id,
            url_builder=lambda e: str(e.orga_urls.schedule),
            item_label_builder=lambda c: ngettext(
                '%(count)d unscheduled', '%(count)d unscheduled', c
            )
            % {'count': c},
            cta=_('Schedule Sessions'),
        )
    )

    append_if_present(
        build_event_action_card(
            title=_('Pending emails'),
            description=_('Review and send queued emails in your event outbox.'),
            icon='envelope-o',
            tone='info',
            counts_by_event=pending_mail_counts,
            events_by_id=events_by_id,
            url_builder=lambda e: str(e.orga_urls.outbox),
            item_label_builder=lambda c: ngettext(
                '%(count)d queued email', '%(count)d queued emails', c
            )
            % {'count': c},
            cta=_('Review & Send Emails'),
        )
    )

    use_draft_list_cta = not (has_past_draft or has_uneditable_draft)
    append_if_present(
        build_event_action_card(
            title=_('Draft events incomplete'),
            description=_('Finish setup and publish when you are ready.'),
            icon='file-text-o',
            tone='caution',
            counts_by_event=draft_counts,
            events_by_id=events_by_id,
            url_builder=lambda e: reverse(
                'eventyay_common:event.index',
                kwargs={'organizer': slug, 'event': e.slug},
            ),
            item_label_builder=lambda _c: _('Draft'),
            cta=_('Open Draft Event'),
            multi_cta=_('Review Drafts') if use_draft_list_cta else None,
            multi_url=f'{events_url}?status=draft' if use_draft_list_cta else None,
        )
    )

    return cards


def build_integrations_card(
    *,
    devices_url: str,
    teams_url: str,
    settings_url: str,
    device_count: int,
    team_member_count: int,
    can_settings: bool,
    can_teams: bool,
) -> ActionRequiredCard | None:
    """Build the organizer-level integrations card when setup items are incomplete."""
    integration_links: list[ActionLink] = []
    if device_count == 0 and can_settings:
        integration_links.append(
            {
                'label': _('Register Check-in Devices'),
                'url': devices_url,
            }
        )
    if team_member_count <= 1 and can_teams:
        integration_links.append(
            {
                'label': _('Invite Team Members'),
                'url': teams_url,
            }
        )
    if not integration_links:
        return None
    return {
        'title': _('Integrations need attention'),
        'count': len(integration_links),
        'description': _('Connect devices, invite teammates, or finish setup.'),
        'icon': 'puzzle-piece',
        'tone': 'info',
        'url': integration_links[0]['url'] if len(integration_links) == 1 else settings_url,
        'cta': (
            integration_links[0]['label']
            if len(integration_links) == 1
            else _('Manage Integrations')
        ),
        'action_links': integration_links if len(integration_links) > 1 else [],
    }


def build_action_required_cards(
    *,
    request,
    organizer,
    full_events: Sequence[Event],
    events_by_id: Mapping[int, Event],
    events_url: str,
    devices_url: str,
    teams_url: str,
    settings_url: str,
    device_count: int,
    team_member_count: int,
    can_settings: bool,
    can_teams: bool,
    change_order_event_ids: Sequence[int],
    settings_event_ids: Sequence[int],
    proposal_event_ids: Sequence[int],
    reviewer_event_ids: Sequence[int],
    team_limits: Sequence[TeamLimitEntry] | None = None,
    manage_mail_event_ids: Sequence[int] | None = None,
    view_order_event_ids: Sequence[int] | None = None,
) -> list[ActionRequiredCard]:
    """Build permission-filtered actionable cards with per-event breakdowns."""
    cards = build_event_action_cards(
        request=request,
        organizer=organizer,
        full_events=full_events,
        events_by_id=events_by_id,
        events_url=events_url,
        change_order_event_ids=change_order_event_ids,
        settings_event_ids=settings_event_ids,
        proposal_event_ids=proposal_event_ids,
        reviewer_event_ids=reviewer_event_ids,
        team_limits=team_limits,
        manage_mail_event_ids=manage_mail_event_ids,
        view_order_event_ids=view_order_event_ids,
    )
    if integrations_card := build_integrations_card(
        devices_url=devices_url,
        teams_url=teams_url,
        settings_url=settings_url,
        device_count=device_count,
        team_member_count=team_member_count,
        can_settings=can_settings,
        can_teams=can_teams,
    ):
        cards.append(integrations_card)
    return cards


def build_organizer_dashboard_overview(request, analytics: Mapping[str, Any]) -> dict[str, Any]:
    """Build KPI, portfolio, tools, activity, and mode flags for the organizer dashboard."""
    organizer = request.organizer
    orgapermset = getattr(request, 'orgapermset', set()) or set()
    now = timezone.now()
    slug = organizer.slug

    events_qs = (
        request.user.get_events_with_any_permission(request)
        .filter(organizer=organizer)
        .order_by('-date_from')
    )
    all_event_ids = list(events_qs.values_list('pk', flat=True))

    with scopes_disabled():
        full_events = list(
            Event.objects.filter(pk__in=all_event_ids)
            .select_related('organizer')
            .only(
                'pk',
                'name',
                'slug',
                'live',
                'has_subevents',
                'date_from',
                'date_to',
                'currency',
                'organizer__slug',
            )
        )
        events_by_id = {e.pk: e for e in full_events}
        live_count = 0
        draft_count = 0
        upcoming_count = 0
        for e in full_events:
            if not e.live:
                draft_count += 1
                continue
            end = e.date_to or e.date_from
            if end and end < now:
                continue
            if e.date_from and e.date_from > now:
                upcoming_count += 1
            else:
                live_count += 1

        order_event_ids = list(
            request.user.get_events_with_permission('can_view_orders', request=request)
            .filter(organizer=organizer)
            .values_list('pk', flat=True)
        )
        change_order_event_ids = list(
            request.user.get_events_with_permission('can_change_orders', request=request)
            .filter(organizer=organizer)
            .values_list('pk', flat=True)
        )
        settings_event_ids = list(
            request.user.get_events_with_permission('can_change_event_settings', request=request)
            .filter(organizer=organizer)
            .values_list('pk', flat=True)
        )
        proposal_event_ids = list(
            request.user.get_events_with_permission('can_change_submissions', request=request)
            .filter(organizer=organizer)
            .values_list('pk', flat=True)
        )
        reviewer_event_ids = list(
            request.user.get_events_with_permission('is_reviewer', request=request)
            .filter(organizer=organizer)
            .values_list('pk', flat=True)
        )

        admin_mode = is_admin_mode_active(request)
        team_limits: list[TeamLimitEntry] = []
        if not admin_mode and full_events:
            user_teams, team_limits = _load_team_limits(organizer, request.user)
            if user_teams:
                _warm_event_permission_cache(request.user, full_events, team_limits)

        list_mail_event_ids = [
            e.pk
            for e in full_events
            if admin_mode or request.user.has_perm('base.list_queuedmail', e)
        ]
        manage_mail_event_ids = [
            e.pk
            for e in full_events
            if e.pk in list_mail_event_ids
            and (admin_mode or request.user.has_perm('base.send_queuedmail', e))
        ]

        paid_orders = 0
        gross_revenue = Decimal('0')
        revenue_by_currency = []
        if order_event_ids:
            paid_orders = Order.objects.filter(
                event_id__in=order_event_ids, status=Order.STATUS_PAID
            ).count()
            revenue_by_currency = list(
                OrderPayment.objects.filter(
                    order__event_id__in=order_event_ids,
                    state=OrderPayment.PAYMENT_STATE_CONFIRMED,
                )
                .values('order__event__currency')
                .annotate(total=Sum('amount'))
                .order_by('-total')
            )

        confirmed_sessions = 0
        if proposal_event_ids:
            confirmed_sessions = Submission.objects.filter(
                event_id__in=proposal_event_ids,
                state=SubmissionStates.CONFIRMED,
            ).count()

        emails_sent = 0
        emails_queued = 0
        if list_mail_event_ids:
            mail_agg = QueuedMail.objects.filter(event_id__in=list_mail_event_ids).aggregate(
                sent_count=Count('pk', filter=Q(sent__isnull=False)),
                queued_count=Count('pk', filter=Q(sent__isnull=True)),
            )
            emails_sent = mail_agg['sent_count'] or 0
            emails_queued = mail_agg['queued_count'] or 0

        # Per-event portfolio stats for first N events (prioritize live, upcoming, recent)
        portfolio_candidates = sorted(
            full_events,
            key=lambda e: (
                0 if (e.live and e.date_from and e.date_from <= now and (not e.date_to or e.date_to >= now)) else 1,
                0 if (e.live and e.date_from and e.date_from > now) else 1,
                0 if not e.live else 1,
                -(e.date_from.timestamp() if e.date_from else 0),
            ),
        )[:8]
        portfolio_ids = [e.pk for e in portfolio_candidates]

        orders_by_event = {}
        revenue_by_event = {}
        sessions_by_event = {}
        order_event_id_set = set(order_event_ids)
        proposal_event_id_set = set(proposal_event_ids)
        portfolio_order_ids = [pk for pk in portfolio_ids if pk in order_event_id_set]
        portfolio_proposal_ids = [pk for pk in portfolio_ids if pk in proposal_event_id_set]
        if portfolio_order_ids:
            for row in (
                Order.objects.filter(event_id__in=portfolio_order_ids)
                .values('event_id')
                .annotate(total=Count('pk'))
            ):
                orders_by_event[row['event_id']] = row['total']
            for row in (
                OrderPayment.objects.filter(
                    order__event_id__in=portfolio_order_ids,
                    state=OrderPayment.PAYMENT_STATE_CONFIRMED,
                )
                .values('order__event_id')
                .annotate(total=Sum('amount'))
            ):
                revenue_by_event[row['order__event_id']] = row['total'] or Decimal('0')
        if portfolio_proposal_ids:
            for row in (
                Submission.objects.filter(
                    event_id__in=portfolio_proposal_ids,
                    state=SubmissionStates.CONFIRMED,
                )
                .values('event_id')
                .annotate(total=Count('pk'))
            ):
                sessions_by_event[row['event_id']] = row['total']

        team_member_count = (
            Team.objects.filter(organizer=organizer)
            .aggregate(n=Count('members', distinct=True))['n']
            or 0
        )
        device_count = Device.objects.filter(organizer=organizer).count()

        org_ct = organizer.logs_content_type
        activity_q = Q(content_type=org_ct, object_id=organizer.pk)
        if all_event_ids:
            activity_q |= Q(event_id__in=all_event_ids)
        activity_entries = list(
            LogEntry.objects.filter(activity_q)
            .select_related('user', 'event')
            .order_by('-datetime', '-id')[:8]
        )

    currency = full_events[0].currency if full_events else (getattr(organizer, 'default_currency', None) or 'USD')
    gross_revenue_is_money = True
    revenue_currencies: list[str] = []
    revenue_filter_options: list[dict[str, str]] = []
    selected_revenue_currency = (request.GET.get('revenue_currency') or '').strip().upper()
    if revenue_by_currency:
        revenue_currencies = [
            row['order__event__currency']
            for row in revenue_by_currency
            if row.get('order__event__currency')
        ]
        if selected_revenue_currency and selected_revenue_currency not in revenue_currencies:
            selected_revenue_currency = ''

        revenue_filter_options = [
            {
                'currency': row['order__event__currency'],
                'label': str(money_filter(row['total'] or Decimal('0'), row['order__event__currency'])),
            }
            for row in revenue_by_currency
            if row.get('order__event__currency')
        ]
        all_currencies_label = ' · '.join(option['label'] for option in revenue_filter_options)

        if selected_revenue_currency:
            selected_row = next(
                row
                for row in revenue_by_currency
                if row.get('order__event__currency') == selected_revenue_currency
            )
            currency = selected_revenue_currency
            gross_revenue = selected_row['total'] or Decimal('0')
            gross_revenue_is_money = True
        else:
            # Never sum amounts across currencies; show the largest single-currency total,
            # or a plain multi-currency summary when several currencies exist.
            top_revenue = revenue_by_currency[0]
            currency = top_revenue['order__event__currency'] or currency
            gross_revenue = top_revenue['total'] or Decimal('0')
            if len(revenue_by_currency) > 1:
                gross_revenue_is_money = False
                gross_revenue = all_currencies_label

    events_url = reverse('eventyay_common:organizer.events', kwargs={'organizer': slug})
    create_event_url = reverse('eventyay_common:events.add') + f'?organizer={slug}'
    settings_url = reverse('eventyay_common:organizer.edit', kwargs={'organizer': slug})
    teams_url = reverse('eventyay_common:organizer.teams', kwargs={'organizer': slug}) + '?section=permissions'
    devices_url = reverse('eventyay_common:organizer.devices', kwargs={'organizer': slug})
    public_profile_url = build_absolute_uri(organizer, 'presale:organizer.index')

    hubspot_url, social_url = _plugin_tool_urls(request)

    can_create = 'can_create_events' in orgapermset
    can_settings = 'can_change_organizer_settings' in orgapermset
    can_teams = 'can_change_teams' in orgapermset

    kpi_cards = [
        {
            'label': _('Live events'),
            'value': live_count,
            'icon': 'rss',
            'tone': 'green',
            'url': events_url,
        },
        {
            'label': _('Draft events'),
            'value': draft_count,
            'icon': 'file-text-o',
            'tone': 'blue',
            'url': events_url,
        },
        {
            'label': _('Upcoming events'),
            'value': upcoming_count,
            'icon': 'calendar',
            'tone': 'purple',
            'url': events_url,
        },
        {
            'label': _('Paid orders'),
            'value': paid_orders,
            'icon': 'shopping-cart',
            'tone': 'orange',
            'url': events_url,
        },
        {
            'label': _('Gross revenue'),
            'value': gross_revenue,
            'value_is_money': gross_revenue_is_money,
            'currency': currency,
            'currencies': revenue_currencies if len(revenue_currencies) > 1 else [],
            'revenue_options': revenue_filter_options if len(revenue_filter_options) > 1 else [],
            'revenue_all_label': (
                ' · '.join(option['label'] for option in revenue_filter_options)
                if len(revenue_filter_options) > 1
                else ''
            ),
            'selected_currency': selected_revenue_currency,
            'icon': 'money',
            'tone': 'green',
            'url': events_url,
        },
        {
            'label': _('Confirmed sessions'),
            'value': confirmed_sessions,
            'icon': 'microphone',
            'tone': 'blue',
            'url': events_url,
        },
        {
            'label': _('Emails sent'),
            'value': emails_sent,
            'icon': 'envelope',
            'tone': 'purple',
            'url': events_url,
        },
        {
            'label': _('Emails queued'),
            'value': emails_queued,
            'icon': 'clock-o',
            'tone': 'muted',
            'url': events_url,
        },
    ]

    portfolio_events = []
    for e in portfolio_candidates:
        status = _event_status(e, now)
        portfolio_events.append(
            {
                'name': str(e.name),
                'status_label': status['label'],
                'status_class': status['class'],
                'start_date': date_format(e.date_from, 'DATE_FORMAT') if e.date_from else '—',
                'orders': orders_by_event.get(e.pk, 0),
                'revenue': revenue_by_event.get(e.pk, Decimal('0')),
                'currency': e.currency,
                'sessions': sessions_by_event.get(e.pk, 0),
                'dashboard_url': reverse(
                    'eventyay_common:event.index',
                    kwargs={'organizer': slug, 'event': e.slug},
                ),
                'is_draft': not e.live,
            }
        )

    total_events = len(full_events)

    event_action_cards = build_event_action_cards(
        request=request,
        organizer=organizer,
        full_events=full_events,
        events_by_id=events_by_id,
        events_url=events_url,
        change_order_event_ids=change_order_event_ids,
        settings_event_ids=settings_event_ids,
        proposal_event_ids=proposal_event_ids,
        reviewer_event_ids=reviewer_event_ids,
        team_limits=team_limits,
        manage_mail_event_ids=manage_mail_event_ids,
        view_order_event_ids=order_event_ids,
    )

    has_meaningful_data = bool(
        event_action_cards
        or live_count
        or upcoming_count
        or paid_orders
        or confirmed_sessions
        or analytics.get('has_orders')
        or analytics.get('has_proposals')
    )
    is_onboarding = not has_meaningful_data

    getting_started = []
    if is_onboarding:
        if can_create:
            getting_started.append(
                {
                    'title': _('Create your first event'),
                    'description': _('Set up tickets, talks, and video under this organizer.'),
                    'icon': 'calendar-plus-o',
                    'tone': 'blue',
                    'url': create_event_url,
                    'cta': _('Create event'),
                }
            )
        if can_settings:
            getting_started.append(
                {
                    'title': _('Complete organizer settings'),
                    'description': _('Add branding, contact details, and public profile information.'),
                    'icon': 'cog',
                    'tone': 'purple',
                    'url': settings_url,
                    'cta': _('Open settings'),
                }
            )
        if can_teams:
            getting_started.append(
                {
                    'title': _('Invite your team'),
                    'description': _('Give colleagues access to events, tickets, and talks.'),
                    'icon': 'user-plus',
                    'tone': 'green',
                    'url': teams_url,
                    'cta': _('Manage teams'),
                }
            )
        if can_settings:
            getting_started.append(
                {
                    'title': _('Connect integrations'),
                    'description': _('Link HubSpot, social accounts, and check-in devices when ready.'),
                    'icon': 'puzzle-piece',
                    'tone': 'orange',
                    'url': hubspot_url or settings_url,
                    'cta': _('Explore tools'),
                }
            )

    action_required: list[ActionRequiredCard] = []
    if not is_onboarding:
        action_required = list(event_action_cards)
        if integrations_card := build_integrations_card(
            devices_url=devices_url,
            teams_url=teams_url,
            settings_url=settings_url,
            device_count=device_count,
            team_member_count=team_member_count,
            can_settings=can_settings,
            can_teams=can_teams,
        ):
            action_required.append(integrations_card)

    organizer_tools = [
        {
            'title': _('HubSpot'),
            'description': _('Sync contacts and CRM data with your events.'),
            'icon': 'exchange',
            'icon_tone': 'blue',
            'badge': _('Connected') if hubspot_url else _('Not connected'),
            'badge_tone': 'success' if hubspot_url else 'muted',
            'url': hubspot_url or settings_url,
            'cta': _('Manage integration') if hubspot_url else _('Set up HubSpot'),
            'available': can_settings,
        },
        {
            'title': _('Social Media'),
            'description': _('Connect accounts used for event promotion.'),
            'icon': 'share-alt',
            'icon_tone': 'green',
            'badge': _('Connected') if social_url else _('Not connected'),
            'badge_tone': 'success' if social_url else 'muted',
            'url': social_url or settings_url,
            'cta': _('Manage accounts') if social_url else _('Connect accounts'),
            'available': can_settings,
        },
        {
            'title': _('Devices'),
            'description': _('Register check-in devices for your events.'),
            'icon': 'tablet',
            'icon_tone': 'orange',
            'badge': (
                ngettext('%(count)d registered', '%(count)d registered', device_count) % {'count': device_count}
                if device_count
                else _('No devices')
            ),
            'badge_tone': 'info' if device_count else 'muted',
            'url': devices_url,
            'cta': _('Manage devices'),
            'available': can_settings,
        },
        {
            'title': _('Teams'),
            'description': _('Manage who can access this organizer account.'),
            'icon': 'users',
            'icon_tone': 'purple',
            'badge': (
                ngettext('%(count)d member', '%(count)d members', team_member_count) % {'count': team_member_count}
                if team_member_count
                else _('No members')
            ),
            'badge_tone': 'info' if team_member_count else 'muted',
            'url': teams_url,
            'cta': _('Manage teams'),
            'available': can_teams,
        },
    ]

    recent_activity = []
    for entry in activity_entries:
        display = entry.action_type
        try:
            rendered = entry.display()
            if rendered:
                display = rendered
        except (TypeError, ValueError, AttributeError):
            pass
        recent_activity.append(
            {
                'title': display,
                'detail': str(entry.event.name) if entry.event_id else str(organizer.name),
                'when': timesince(entry.datetime),
                'icon': 'bolt' if entry.event_id else 'building',
                'tone': 'blue' if entry.event_id else 'green',
            }
        )

    subtitle = (
        _('Get started with your organizer account.')
        if is_onboarding
        else _('Overview across all events under this organizer.')
    )

    return {
        'is_onboarding': is_onboarding,
        'dashboard_subtitle': subtitle,
        'kpi_cards': kpi_cards,
        'getting_started': getting_started,
        'action_required': action_required,
        'portfolio_events': portfolio_events,
        'total_events': total_events,
        'organizer_tools': [t for t in organizer_tools if t.get('available')],
        'recent_activity': recent_activity,
        'public_profile_url': public_profile_url,
        'create_event_url': create_event_url,
        'events_list_url': events_url,
        'organizer_settings_url': settings_url,
        'can_create_event': can_create,
        'can_change_organizer_settings': can_settings,
        'revenue_currencies': revenue_currencies if len(revenue_currencies) > 1 else [],
        'selected_revenue_currency': selected_revenue_currency,
    }
