"""Overview context for the organizer dashboard (onboarding + data-rich)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any, TypedDict

from django.db.models import Count, Exists, OuterRef, Q, Sum
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.timesince import timesince
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django_scopes import scope, scopes_disabled

from eventyay.base.models import (
    Device,
    Event,
    LogEntry,
    Order,
    OrderPayment,
    OrderRefund,
    QueuedMail,
    ReviewPhase,
    Submission,
    SubmissionStates,
    TalkSlot,
    Team,
)
from eventyay.base.models.orders import CancellationRequest
from eventyay.base.templatetags.money import money_filter
from eventyay.common.permissions import is_admin_mode_active
from eventyay.eventyay_common.navigation import get_organizer_navigation
from eventyay.multidomain.urlreverse import build_absolute_uri
from eventyay.talk_rules.submission import get_missing_reviews


MAX_VISIBLE_ACTION_EVENTS = 4


class ActionEventItem(TypedDict):
    name: str
    count: int
    count_label: str
    url: str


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
    action_links: list[dict[str, str]]


class ActionQueueRow(TypedDict):
    event_name: str
    event_slug: str
    event_url: str
    title: str
    subtitle: str
    status_label: str
    timestamp: Any
    action_url: str
    action_label: str


class ActionQueueEventFilter(TypedDict):
    name: str
    slug: str
    count: int
    native_url: str


ACTION_ITEM_SPECS: dict[str, dict[str, str]] = {
    'orders-approval': {
        'title': _('Orders need approval'),
        'description': _('Approve or deny pending ticket orders across your events.'),
        'icon': 'shopping-cart',
        'tone': 'warning',
        'column_item': _('Order'),
        'column_details': _('Buyer & total'),
        'column_status': _('Ordered'),
    },
    'pending-refunds': {
        'title': _('Pending refunds'),
        'description': _('Process or complete open order refunds across your events.'),
        'icon': 'undo',
        'tone': 'danger',
        'column_item': _('Order / Refund'),
        'column_details': _('Amount & provider'),
        'column_status': _('State'),
    },
    'cancellation-requests': {
        'title': _('Cancellation requests'),
        'description': _('Review attendee requests to cancel orders across your events.'),
        'icon': 'ban',
        'tone': 'warning',
        'column_item': _('Order'),
        'column_details': _('Buyer & cancellation fee'),
        'column_status': _('Requested'),
    },
    'overpaid-orders': {
        'title': _('Overpaid orders'),
        'description': _('Review overpaid orders and issue refunds if needed.'),
        'icon': 'credit-card',
        'tone': 'warning',
        'column_item': _('Order'),
        'column_details': _('Buyer & total'),
        'column_status': _('Status'),
    },
    'pending-paid-orders': {
        'title': _('Fully paid pending orders'),
        'description': _('Orders paid in full but not marked paid (check quota).'),
        'icon': 'exclamation-circle',
        'tone': 'danger',
        'column_item': _('Order'),
        'column_details': _('Buyer & total'),
        'column_status': _('Status'),
    },
    'proposals-review': {
        'title': _('Proposals requiring review'),
        'description': _('Review submitted proposals awaiting evaluation across your events.'),
        'icon': 'star-half-o',
        'tone': 'info',
        'column_item': _('Proposal'),
        'column_details': _('Track & speakers'),
        'column_status': _('State'),
    },
    'unconfirmed-sessions': {
        'title': _('Sessions requiring confirmation'),
        'description': _('Follow up on accepted sessions awaiting speaker confirmation across your events.'),
        'icon': 'exclamation-triangle',
        'tone': 'danger',
        'column_item': _('Session'),
        'column_details': _('Track & speakers'),
        'column_status': _('State'),
    },
    'unscheduled-sessions': {
        'title': _('Unscheduled sessions'),
        'description': _('Assign confirmed sessions to a room and time slot across your events.'),
        'icon': 'calendar-times-o',
        'tone': 'warning',
        'column_item': _('Session'),
        'column_details': _('Track & speakers'),
        'column_status': _('State'),
    },
    'pending-emails': {
        'title': _('Pending emails'),
        'description': _('Review and send queued emails across your event outboxes.'),
        'icon': 'envelope-o',
        'tone': 'info',
        'column_item': _('Subject'),
        'column_details': _('Recipients'),
        'column_status': _('Status'),
    },
}


def _is_hubspot_nav_item(item: dict) -> bool:
    url = item.get('url', '')
    label = str(item.get('label', '')).lower()
    return 'hubspot' in url or label == 'hubspot'


def _is_social_media_nav_item(item: dict) -> bool:
    url = item.get('url', '')
    label = str(item.get('label', '')).lower()
    return 'socialmedia' in url or 'social_media' in url or 'social-media' in url or label == 'social media accounts'


def _event_status(event: Event, now) -> dict[str, str]:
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

    if len(affected_events) == 1:
        card_url = affected_events[0]['url']
        card_cta = cta
    elif multi_url:
        card_url = multi_url
        card_cta = multi_cta or cta
    else:
        card_url = affected_events[0]['url']
        card_cta = cta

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
    }


def _action_items_url(slug: str, action_type: str) -> str:
    return reverse(
        'eventyay_common:organizer.action_items',
        kwargs={'organizer': slug, 'action_type': action_type},
    )


def _prefetched_team_limits(request, organizer, has_talk_access: bool) -> list[tuple[Team, set[int], list[Any]]]:
    if is_admin_mode_active(request) or not has_talk_access:
        return []
    with scopes_disabled():
        user_teams = list(
            Team.objects.filter(organizer=organizer, members=request.user).prefetch_related(
                'limit_events', 'limit_tracks'
            )
        )
        return [
            (
                team,
                {ev.pk for ev in team.limit_events.all()},
                list(team.limit_tracks.all()),
            )
            for team in user_teams
        ]


def _unscheduled_submissions_qs(event: Event):
    has_visible_slot = TalkSlot.objects.filter(
        schedule__event=event,
        schedule__version__isnull=True,
        is_visible=True,
        submission_id=OuterRef('pk'),
    )
    has_unplaced_slot = has_visible_slot.filter(
        Q(start__isnull=True) | Q(room__isnull=True)
    )
    return event.submissions.filter(state=SubmissionStates.CONFIRMED).filter(
        Exists(has_unplaced_slot) | ~Exists(has_visible_slot)
    )


def _team_allowed_track_ids(
    *,
    event_id: int,
    team_limits: list[tuple[Team, set[int], list[Any]]],
    reviewers_only: bool,
) -> set[int] | None:
    """Return allowed track IDs for an event from prefetched teams, or None if unlimited."""
    applicable = [
        (team, tracks)
        for team, limit_event_ids, tracks in team_limits
        if (team.all_events or event_id in limit_event_ids)
        and (team.is_reviewer if reviewers_only else (team.is_reviewer or team.can_change_submissions))
    ]
    if not applicable:
        return None
    if any(not tracks for _, tracks in applicable):
        return None
    return {
        track.pk
        for _, tracks in applicable
        for track in tracks
        if track.event_id == event_id
    }


def build_action_required_cards(
    *,
    request,
    organizer,
    full_events: list[Event],
    events_by_id: Mapping[int, Event],
    events_url: str,
    devices_url: str,
    teams_url: str,
    settings_url: str,
    device_count: int,
    team_member_count: int,
    can_settings: bool,
    can_teams: bool,
    change_order_event_ids: list[int],
    settings_event_ids: list[int],
    proposal_event_ids: list[int],
    reviewer_event_ids: list[int],
) -> list[ActionRequiredCard]:
    """Build permission-filtered actionable cards with per-event breakdowns."""
    slug = organizer.slug
    admin_mode = is_admin_mode_active(request)
    cards: list[ActionRequiredCard] = []

    change_order_id_set = set(change_order_event_ids)
    settings_id_set = set(settings_event_ids)
    proposal_id_set = set(proposal_event_ids)
    reviewer_id_set = set(reviewer_event_ids)

    team_limits = _prefetched_team_limits(
        request, organizer, bool(proposal_id_set or reviewer_id_set)
    )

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
    now = timezone.now()

    for event in full_events:
        event_id = event.pk
        can_change_orders = event_id in change_order_id_set
        can_change_settings = event_id in settings_id_set
        can_change_proposals = event_id in proposal_id_set
        is_reviewer = event_id in reviewer_id_set

        if can_change_settings and not event.live:
            draft_counts[event_id] = 1
            end = event.date_to or event.date_from
            if end and end < now:
                has_past_draft = True

        if not (can_change_orders or can_change_proposals or is_reviewer):
            continue

        with scope(event=event):
            if can_change_orders:
                order_agg = Order.annotate_overpayments(event.orders).aggregate(
                    approval=Count(
                        'pk',
                        filter=Q(status=Order.STATUS_PENDING, require_approval=True),
                    ),
                    overpaid=Count(
                        'pk',
                        filter=(
                            Q(~Q(status=Order.STATUS_CANCELED) & Q(pending_sum_t__lt=0))
                            | Q(Q(status=Order.STATUS_CANCELED) & Q(pending_sum_rc__lt=0))
                        ),
                    ),
                    pending_paid=Count(
                        'pk',
                        filter=Q(
                            status__in=(Order.STATUS_EXPIRED, Order.STATUS_PENDING),
                            pending_sum_t__lte=0,
                            require_approval=False,
                        ),
                    ),
                )
                if count := order_agg['approval']:
                    approval_counts[event_id] = count
                if count := order_agg['overpaid']:
                    overpaid_counts[event_id] = count
                if count := order_agg['pending_paid']:
                    pending_paid_counts[event_id] = count

                if count := OrderRefund.objects.filter(
                    order__event=event,
                    state__in=(
                        OrderRefund.REFUND_STATE_CREATED,
                        OrderRefund.REFUND_STATE_TRANSIT,
                        OrderRefund.REFUND_STATE_EXTERNAL,
                    ),
                ).count():
                    refund_counts[event_id] = count

                if count := CancellationRequest.objects.filter(order__event=event).count():
                    cancellation_counts[event_id] = count

            if can_change_proposals or is_reviewer:
                allowed_tracks = (
                    None
                    if admin_mode
                    else _team_allowed_track_ids(
                        event_id=event_id,
                        team_limits=team_limits,
                        reviewers_only=not can_change_proposals,
                    )
                )
                has_open_review = ReviewPhase.objects.filter(
                    event=event,
                    is_active=True,
                    can_review=True,
                ).exists()
                can_list_reviews = admin_mode or request.user.has_perm('base.list_review', event)

                if is_reviewer and has_open_review and can_list_reviews:
                    if count := get_missing_reviews(event, request.user).count():
                        review_counts[event_id] = count
                        review_urls[event_id] = f'{event.orga_urls.reviews}?state=submitted'
                elif can_change_proposals:
                    submitted_qs = event.submissions.filter(
                        state=SubmissionStates.SUBMITTED,
                        reviews__isnull=True,
                    )
                    if allowed_tracks is not None:
                        submitted_qs = (
                            submitted_qs.filter(track_id__in=allowed_tracks)
                            if allowed_tracks
                            else submitted_qs.none()
                        )
                    if count := submitted_qs.count():
                        review_counts[event_id] = count
                        if can_list_reviews and ReviewPhase.objects.filter(event=event, is_active=True).exists():
                            review_urls[event_id] = (
                                f'{event.orga_urls.reviews}?state=submitted&review-count=0,0'
                            )
                        else:
                            review_urls[event_id] = f'{event.orga_urls.submissions}?state=submitted'

            if can_change_proposals:
                allowed_tracks = (
                    None
                    if admin_mode
                    else _team_allowed_track_ids(
                        event_id=event_id,
                        team_limits=team_limits,
                        reviewers_only=False,
                    )
                )

                if admin_mode or request.user.has_perm('base.orga_update_submission', event):
                    acc_qs = event.submissions.filter(state=SubmissionStates.ACCEPTED)
                    if allowed_tracks is not None:
                        acc_qs = (
                            acc_qs.filter(track_id__in=allowed_tracks)
                            if allowed_tracks
                            else acc_qs.none()
                        )
                    if count := acc_qs.count():
                        unconfirmed_counts[event_id] = count

                if admin_mode or request.user.has_perm('base.release_schedule', event):
                    unscheduled_qs = _unscheduled_submissions_qs(event)
                    if allowed_tracks is not None:
                        unscheduled_qs = (
                            unscheduled_qs.filter(track_id__in=allowed_tracks)
                            if allowed_tracks
                            else unscheduled_qs.none()
                        )
                    if count := unscheduled_qs.count():
                        unscheduled_counts[event_id] = count

                if admin_mode or (
                    request.user.has_perm('base.list_queuedmail', event)
                    and request.user.has_perm('base.send_queuedmail', event)
                ):
                    if count := event.queued_mails.filter(
                        sent__isnull=True,
                        is_draft=False,
                        is_system_notice=False,
                    ).count():
                        pending_mail_counts[event_id] = count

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
            multi_url=_action_items_url(slug, 'orders-approval'),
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
            multi_url=_action_items_url(slug, 'pending-refunds'),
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
            multi_url=_action_items_url(slug, 'cancellation-requests'),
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
            multi_url=_action_items_url(slug, 'overpaid-orders'),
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
            multi_url=_action_items_url(slug, 'pending-paid-orders'),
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
            multi_url=_action_items_url(slug, 'proposals-review'),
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
            multi_url=_action_items_url(slug, 'unconfirmed-sessions'),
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
            multi_url=_action_items_url(slug, 'unscheduled-sessions'),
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
            multi_url=_action_items_url(slug, 'pending-emails'),
        )
    )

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
            multi_cta=_('Review Drafts'),
            multi_url=(
                f'{events_url}?status=draft&status=past'
                if has_past_draft
                else f'{events_url}?status=draft'
            ),
        )
    )

    integration_links: list[dict[str, str]] = []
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
    if integration_links:
        cards.append(
            {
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
        )

    return cards


def build_organizer_action_items(
    request,
    action_type: str,
    event_slug: str = '',
) -> dict[str, Any] | None:
    """Build cross-event actionable queue rows for a single organizer action type."""
    spec = ACTION_ITEM_SPECS.get(action_type)
    if spec is None:
        return None

    organizer = request.organizer
    slug = organizer.slug
    admin_mode = is_admin_mode_active(request)

    events_qs = (
        request.user.get_events_with_any_permission(request)
        .filter(organizer=organizer)
        .order_by('-date_from', 'name')
    )
    all_event_ids = list(events_qs.values_list('pk', flat=True))

    with scopes_disabled():
        full_events = list(
            Event.objects.filter(pk__in=all_event_ids)
            .select_related('organizer')
            .only('pk', 'name', 'slug', 'live', 'date_from', 'date_to', 'currency', 'organizer__slug')
            .order_by('-date_from', 'name')
        )
        change_order_id_set = set(
            request.user.get_events_with_permission('can_change_orders', request=request)
            .filter(organizer=organizer)
            .values_list('pk', flat=True)
        )
        proposal_id_set = set(
            request.user.get_events_with_permission('can_change_submissions', request=request)
            .filter(organizer=organizer)
            .values_list('pk', flat=True)
        )
        reviewer_id_set = set(
            request.user.get_events_with_permission('is_reviewer', request=request)
            .filter(organizer=organizer)
            .values_list('pk', flat=True)
        )

    team_limits = _prefetched_team_limits(
        request, organizer, bool(proposal_id_set or reviewer_id_set)
    )

    items: list[ActionQueueRow] = []
    event_filters: list[ActionQueueEventFilter] = []
    total_count = 0

    def order_detail_url(event: Event, code: str) -> str:
        return reverse(
            'control:event.order',
            kwargs={'organizer': slug, 'event': event.slug, 'code': code},
        )

    def orders_list_url(event: Event, status_filter: str) -> str:
        base_url = reverse(
            'control:event.orders',
            kwargs={'organizer': slug, 'event': event.slug},
        )
        return f'{base_url}?status={status_filter}'

    def speaker_names(submission: Submission) -> str:
        names = [
            speaker.get_display_name()
            for speaker in submission.speakers.all()
        ]
        return ', '.join(names) if names else _('No speaker assigned')

    for event in full_events:
        event_id = event.pk
        can_change_orders = event_id in change_order_id_set
        can_change_proposals = event_id in proposal_id_set
        is_reviewer = event_id in reviewer_id_set
        event_rows: list[ActionQueueRow] = []
        native_url = ''

        with scope(event=event):
            if action_type == 'orders-approval' and can_change_orders:
                native_url = orders_list_url(event, 'pa')
                for order in event.orders.filter(
                    status=Order.STATUS_PENDING,
                    require_approval=True,
                ).order_by('-datetime', '-pk'):
                    buyer = order.email or _('No email')
                    total_display = str(money_filter(order.total, event.currency))
                    event_rows.append(
                        {
                            'event_name': str(event.name),
                            'event_slug': event.slug,
                            'event_url': native_url,
                            'title': order.code,
                            'subtitle': f'{buyer} · {total_display}',
                            'status_label': order.get_status_display(),
                            'timestamp': order.datetime,
                            'action_url': order_detail_url(event, order.code),
                            'action_label': _('Review Order'),
                        }
                    )

            elif action_type == 'pending-refunds' and can_change_orders:
                native_url = reverse(
                    'control:event.orders.refunds',
                    kwargs={'organizer': slug, 'event': event.slug},
                )
                refunds = (
                    OrderRefund.objects.filter(
                        order__event=event,
                        state__in=(
                            OrderRefund.REFUND_STATE_CREATED,
                            OrderRefund.REFUND_STATE_TRANSIT,
                            OrderRefund.REFUND_STATE_EXTERNAL,
                        ),
                    )
                    .select_related('order')
                    .order_by('-created', '-pk')
                )
                for refund in refunds:
                    amount_display = str(money_filter(refund.amount, event.currency))
                    event_rows.append(
                        {
                            'event_name': str(event.name),
                            'event_slug': event.slug,
                            'event_url': native_url,
                            'title': f'{refund.order.code} (#{refund.local_id})',
                            'subtitle': f'{amount_display} · {refund.provider}',
                            'status_label': refund.get_state_display(),
                            'timestamp': refund.created,
                            'action_url': order_detail_url(event, refund.order.code),
                            'action_label': _('Process Refund'),
                        }
                    )

            elif action_type == 'cancellation-requests' and can_change_orders:
                native_url = orders_list_url(event, 'rc')
                reqs = (
                    CancellationRequest.objects.filter(order__event=event)
                    .select_related('order')
                    .order_by('-created', '-pk')
                )
                for req_obj in reqs:
                    buyer = req_obj.order.email or _('No email')
                    fee_display = str(money_filter(req_obj.cancellation_fee, event.currency))
                    event_rows.append(
                        {
                            'event_name': str(event.name),
                            'event_slug': event.slug,
                            'event_url': native_url,
                            'title': req_obj.order.code,
                            'subtitle': f'{buyer} · ' + _('Fee: %(fee)s') % {'fee': fee_display},
                            'status_label': req_obj.order.get_status_display(),
                            'timestamp': req_obj.created,
                            'action_url': order_detail_url(event, req_obj.order.code),
                            'action_label': _('Review Request'),
                        }
                    )

            elif action_type == 'overpaid-orders' and can_change_orders:
                native_url = orders_list_url(event, 'overpaid')
                orders = Order.annotate_overpayments(event.orders).filter(
                    Q(~Q(status=Order.STATUS_CANCELED) & Q(pending_sum_t__lt=0))
                    | Q(Q(status=Order.STATUS_CANCELED) & Q(pending_sum_rc__lt=0))
                ).order_by('-datetime', '-pk')
                for order in orders:
                    buyer = order.email or _('No email')
                    total_display = str(money_filter(order.total, event.currency))
                    event_rows.append(
                        {
                            'event_name': str(event.name),
                            'event_slug': event.slug,
                            'event_url': native_url,
                            'title': order.code,
                            'subtitle': f'{buyer} · {total_display}',
                            'status_label': order.get_status_display(),
                            'timestamp': order.datetime,
                            'action_url': order_detail_url(event, order.code),
                            'action_label': _('Review Order'),
                        }
                    )

            elif action_type == 'pending-paid-orders' and can_change_orders:
                native_url = orders_list_url(event, 'pendingpaid')
                orders = Order.annotate_overpayments(event.orders).filter(
                    status__in=(Order.STATUS_EXPIRED, Order.STATUS_PENDING),
                    pending_sum_t__lte=0,
                    require_approval=False,
                ).order_by('-datetime', '-pk')
                for order in orders:
                    buyer = order.email or _('No email')
                    total_display = str(money_filter(order.total, event.currency))
                    event_rows.append(
                        {
                            'event_name': str(event.name),
                            'event_slug': event.slug,
                            'event_url': native_url,
                            'title': order.code,
                            'subtitle': f'{buyer} · {total_display}',
                            'status_label': order.get_status_display(),
                            'timestamp': order.datetime,
                            'action_url': order_detail_url(event, order.code),
                            'action_label': _('Review Order'),
                        }
                    )

            elif action_type == 'proposals-review' and (can_change_proposals or is_reviewer):
                allowed_tracks = (
                    None
                    if admin_mode
                    else _team_allowed_track_ids(
                        event_id=event_id,
                        team_limits=team_limits,
                        reviewers_only=not can_change_proposals,
                    )
                )
                has_open_review = ReviewPhase.objects.filter(
                    event=event, is_active=True, can_review=True
                ).exists()
                can_list_reviews = admin_mode or request.user.has_perm('base.list_review', event)

                submissions_qs = event.submissions.none()
                use_review_url = False
                if is_reviewer and has_open_review and can_list_reviews:
                    submissions_qs = get_missing_reviews(event, request.user).select_related(
                        'track', 'event', 'event__organizer'
                    ).prefetch_related('speakers')
                    native_url = f'{event.orga_urls.reviews}?state=submitted'
                    use_review_url = True
                elif can_change_proposals:
                    submissions_qs = (
                        event.submissions.filter(
                            state=SubmissionStates.SUBMITTED,
                            reviews__isnull=True,
                        )
                        .select_related('track', 'event', 'event__organizer')
                        .prefetch_related('speakers')
                        .order_by('-created', '-pk')
                    )
                    if allowed_tracks is not None:
                        submissions_qs = (
                            submissions_qs.filter(track_id__in=allowed_tracks)
                            if allowed_tracks
                            else submissions_qs.none()
                        )
                    if can_list_reviews and ReviewPhase.objects.filter(event=event, is_active=True).exists():
                        native_url = f'{event.orga_urls.reviews}?state=submitted&review-count=0,0'
                        use_review_url = True
                    else:
                        native_url = f'{event.orga_urls.submissions}?state=submitted'

                for sub in submissions_qs:
                    track_label = str(sub.track.name) if sub.track_id else _('No track')
                    event_rows.append(
                        {
                            'event_name': str(event.name),
                            'event_slug': event.slug,
                            'event_url': native_url,
                            'title': f'{sub.code} · {sub.title}',
                            'subtitle': f'{track_label} · {speaker_names(sub)}',
                            'status_label': sub.get_state_display(),
                            'timestamp': sub.created,
                            'action_url': str(sub.orga_urls.reviews if use_review_url else sub.orga_urls.base),
                            'action_label': _('Review Proposal'),
                        }
                    )

            elif action_type == 'unconfirmed-sessions' and can_change_proposals:
                if admin_mode or request.user.has_perm('base.orga_update_submission', event):
                    native_url = f'{event.orga_urls.submissions}?state=accepted'
                    allowed_tracks = (
                        None
                        if admin_mode
                        else _team_allowed_track_ids(
                            event_id=event_id,
                            team_limits=team_limits,
                            reviewers_only=False,
                        )
                    )
                    subs_qs = (
                        event.submissions.filter(state=SubmissionStates.ACCEPTED)
                        .select_related('track', 'event', 'event__organizer')
                        .prefetch_related('speakers')
                        .order_by('-created', '-pk')
                    )
                    if allowed_tracks is not None:
                        subs_qs = (
                            subs_qs.filter(track_id__in=allowed_tracks)
                            if allowed_tracks
                            else subs_qs.none()
                        )
                    for sub in subs_qs:
                        track_label = str(sub.track.name) if sub.track_id else _('No track')
                        event_rows.append(
                            {
                                'event_name': str(event.name),
                                'event_slug': event.slug,
                                'event_url': native_url,
                                'title': f'{sub.code} · {sub.title}',
                                'subtitle': f'{track_label} · {speaker_names(sub)}',
                                'status_label': sub.get_state_display(),
                                'timestamp': sub.created,
                                'action_url': str(sub.orga_urls.base),
                                'action_label': _('Confirm Session'),
                            }
                        )

            elif action_type == 'unscheduled-sessions' and can_change_proposals:
                if admin_mode or request.user.has_perm('base.release_schedule', event):
                    native_url = str(event.orga_urls.schedule)
                    allowed_tracks = (
                        None
                        if admin_mode
                        else _team_allowed_track_ids(
                            event_id=event_id,
                            team_limits=team_limits,
                            reviewers_only=False,
                        )
                    )
                    subs_qs = (
                        _unscheduled_submissions_qs(event)
                        .select_related('track', 'event', 'event__organizer')
                        .prefetch_related('speakers')
                        .order_by('-created', '-pk')
                    )
                    if allowed_tracks is not None:
                        subs_qs = (
                            subs_qs.filter(track_id__in=allowed_tracks)
                            if allowed_tracks
                            else subs_qs.none()
                        )
                    for sub in subs_qs:
                        track_label = str(sub.track.name) if sub.track_id else _('No track')
                        event_rows.append(
                            {
                                'event_name': str(event.name),
                                'event_slug': event.slug,
                                'event_url': native_url,
                                'title': f'{sub.code} · {sub.title}',
                                'subtitle': f'{track_label} · {speaker_names(sub)}',
                                'status_label': sub.get_state_display(),
                                'timestamp': sub.created,
                                'action_url': native_url,
                                'action_label': _('Open Schedule'),
                            }
                        )

            elif action_type == 'pending-emails' and can_change_proposals:
                if admin_mode or (
                    request.user.has_perm('base.list_queuedmail', event)
                    and request.user.has_perm('base.send_queuedmail', event)
                ):
                    native_url = str(event.orga_urls.outbox)
                    mails_qs = (
                        event.queued_mails.filter(
                            sent__isnull=True,
                            is_draft=False,
                            is_system_notice=False,
                        )
                        .select_related('event', 'event__organizer')
                        .prefetch_related('to_users')
                        .order_by('-pk')
                    )
                    for mail in mails_qs:
                        recipients = [u.email for u in mail.to_users.all() if u.email]
                        if mail.to:
                            recipients.append(mail.to)
                        event_rows.append(
                            {
                                'event_name': str(event.name),
                                'event_slug': event.slug,
                                'event_url': native_url,
                                'title': mail.subject or _('(No subject)'),
                                'subtitle': ', '.join(recipients) or _('No recipients'),
                                'status_label': _('Queued'),
                                'timestamp': mail.scheduled_at,
                                'action_url': str(mail.urls.base),
                                'action_label': _('Open Email'),
                            }
                        )

        if event_rows:
            total_count += len(event_rows)
            event_filters.append(
                {
                    'name': str(event.name),
                    'slug': event.slug,
                    'count': len(event_rows),
                    'native_url': native_url,
                }
            )
            if not event_slug or event.slug == event_slug:
                items.extend(event_rows)

    selected_event = next((ef for ef in event_filters if ef['slug'] == event_slug), None)
    return {
        'action_type': action_type,
        'spec': spec,
        'items': items,
        'total_count': total_count,
        'filtered_count': len(items),
        'event_filters': event_filters,
        'selected_event_slug': selected_event['slug'] if selected_event else '',
        'selected_event': selected_event,
        'dashboard_url': reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': slug}),
        'base_action_url': _action_items_url(slug, action_type),
    }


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
            .only('pk', 'name', 'slug', 'live', 'date_from', 'date_to', 'currency', 'organizer__slug')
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
        if proposal_event_ids:
            mail_agg = QueuedMail.objects.filter(event_id__in=proposal_event_ids).aggregate(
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

    has_open_reviews = False
    if reviewer_event_ids and not (
        live_count
        or upcoming_count
        or paid_orders
        or confirmed_sessions
        or analytics.get('has_orders')
        or analytics.get('has_proposals')
    ):
        for event_id in reviewer_event_ids:
            event = events_by_id.get(event_id)
            if event is None:
                continue
            with scope(event=event):
                if (
                    ReviewPhase.objects.filter(
                        event=event,
                        is_active=True,
                        can_review=True,
                    ).exists()
                    and get_missing_reviews(event, request.user).exists()
                ):
                    has_open_reviews = True
                    break

    has_meaningful_data = bool(
        live_count
        or upcoming_count
        or paid_orders
        or confirmed_sessions
        or analytics.get('has_orders')
        or analytics.get('has_proposals')
        or has_open_reviews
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
        action_required = build_action_required_cards(
            request=request,
            organizer=organizer,
            full_events=full_events,
            events_by_id=events_by_id,
            events_url=events_url,
            devices_url=devices_url,
            teams_url=teams_url,
            settings_url=settings_url,
            device_count=device_count,
            team_member_count=team_member_count,
            can_settings=can_settings,
            can_teams=can_teams,
            change_order_event_ids=change_order_event_ids,
            settings_event_ids=settings_event_ids,
            proposal_event_ids=proposal_event_ids,
            reviewer_event_ids=reviewer_event_ids,
        )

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
