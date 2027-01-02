"""Role-aware context builders for the common personal event dashboard (#5141)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from allauth.account.models import EmailAddress
from django.db.models import Count, Q
from django.http import HttpRequest
from django.urls import NoReverseMatch, reverse
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Event, Order, Organizer, Submission, User
from eventyay.base.models.submission import SubmissionStates
from eventyay.eventyay_common.onboarding import (
    _base_event_card,
    _event_date_range,
    _event_location_label,
    _event_time_label,
    build_organiser_dashboard_context,
    build_profile_prompt_context,
)
from eventyay.eventyay_common.permissions import (
    managed_event_entry_url,
    review_only_event_ids,
)
from eventyay.multidomain.urlreverse import eventreverse


ATTENTION_PER_CATEGORY_LIMIT = 6
PERSONAL_EVENTS_LIMIT = 8
TICKETS_SUMMARY_LIMIT = 5
SESSIONS_SUMMARY_LIMIT = 5
RECENT_ACTIVITY_LIMIT = 5
ORGANISER_SPACES_LIMIT = 6

_INACTIVE_ORDER_STATUSES = (Order.STATUS_CANCELED, Order.STATUS_EXPIRED)
_INACTIVE_SUBMISSION_STATES = (
    SubmissionStates.REJECTED,
    SubmissionStates.CANCELED,
    SubmissionStates.WITHDRAWN,
    SubmissionStates.DELETED,
)


def user_has_verified_email(user: User | None) -> bool:
    """Return True when ``user`` has a verified allauth email matching ``user.email``."""
    if not user or not user.is_authenticated or not user.email:
        return False
    return EmailAddress.objects.filter(
        user=user,
        email__iexact=user.email,
        verified=True,
    ).exists()


def _today_start() -> datetime:
    return now().replace(hour=0, minute=0, second=0, microsecond=0)


def _upcoming_event_q(cutoff: datetime) -> Q:
    return Q(date_to__gte=cutoff) | Q(date_to__isnull=True, date_from__gte=cutoff)


def _upcoming_related_event_q(cutoff: datetime) -> Q:
    return Q(event__date_to__gte=cutoff) | Q(event__date_to__isnull=True, event__date_from__gte=cutoff)


def _safe_event_url(event: Event, url_name: str, **kwargs: Any) -> str:
    try:
        return eventreverse(event, url_name, kwargs=kwargs or None)
    except NoReverseMatch:
        return ''


def _safe_reverse(url_name: str, **kwargs: Any) -> str:
    try:
        return reverse(url_name, kwargs=kwargs or None)
    except NoReverseMatch:
        return ''


def _order_status_badge(order: Order) -> dict[str, str]:
    if order.status == Order.STATUS_PAID:
        return {'label': str(_('Confirmed')), 'tone': 'success'}
    if order.status == Order.STATUS_PENDING:
        if order.require_approval:
            return {'label': str(_('Approval pending')), 'tone': 'warning'}
        return {'label': str(_('Payment pending')), 'tone': 'warning'}
    if order.status == Order.STATUS_CANCELED:
        return {'label': str(_('Canceled')), 'tone': 'muted'}
    if order.status == Order.STATUS_EXPIRED:
        return {'label': str(_('Expired')), 'tone': 'muted'}
    return {'label': str(order.get_status_display()), 'tone': 'muted'}


def _submission_status_badge(submission: Submission) -> dict[str, str]:
    state = submission.state
    if state == SubmissionStates.CONFIRMED:
        return {'label': str(_('Confirmed')), 'tone': 'success'}
    if state == SubmissionStates.ACCEPTED:
        return {'label': str(_('Confirmation needed')), 'tone': 'warning'}
    if state == SubmissionStates.SUBMITTED:
        return {'label': str(_('Submitted')), 'tone': 'accent'}
    if state == SubmissionStates.DRAFT:
        return {'label': str(_('Draft')), 'tone': 'muted'}
    if state == SubmissionStates.REJECTED:
        return {'label': str(_('Not accepted')), 'tone': 'muted'}
    if state in (SubmissionStates.WITHDRAWN, SubmissionStates.CANCELED):
        return {'label': str(_('Withdrawn')), 'tone': 'muted'}
    return {'label': str(submission.get_state_display()), 'tone': 'muted'}


def _managed_event_status_badge(event: Event) -> dict[str, str]:
    if event.live:
        return {'label': str(_('Live')), 'tone': 'success'}
    return {'label': str(_('Draft')), 'tone': 'muted'}


def _role_badge(role_key: str) -> dict[str, str]:
    mapping = {
        'attendee': {'label': str(_('Attendee')), 'tone': 'primary'},
        'speaker': {'label': str(_('Speaker')), 'tone': 'accent'},
        'organiser': {'label': str(_('Organiser')), 'tone': 'success'},
        'reviewer': {'label': str(_('Reviewer')), 'tone': 'warning'},
    }
    return mapping[role_key]


def _order_detail_url(order: Order) -> str:
    return _safe_event_url(
        order.event,
        'presale:event.order',
        order=order.code,
        secret=order.secret,
    ) or _safe_reverse('eventyay_common:orders')


def _submission_detail_url(submission: Submission) -> str:
    return _safe_reverse(
        'cfp:event.user.submission.edit',
        organizer=submission.event.organizer.slug,
        event=submission.event.slug,
        code=submission.code,
    ) or _safe_reverse('eventyay_common:sessions')


def _fetch_user_orders(user: User, *, has_verified_email: bool, limit: int = TICKETS_SUMMARY_LIMIT) -> list[Order]:
    if not has_verified_email:
        return []
    with scopes_disabled():
        return list(
            Order.objects.filter(email__iexact=user.email)
            .select_related('event', 'event__organizer')
            .order_by('-datetime')[:limit]
        )


def _fetch_upcoming_active_orders(user: User, *, has_verified_email: bool, cutoff: datetime) -> list[Order]:
    if not has_verified_email:
        return []
    with scopes_disabled():
        return list(
            Order.objects.filter(email__iexact=user.email)
            .exclude(status__in=_INACTIVE_ORDER_STATUSES)
            .filter(_upcoming_related_event_q(cutoff))
            .select_related('event', 'event__organizer')
            .prefetch_related('event___settings_objects')
            .order_by('event__date_from', 'datetime')[:PERSONAL_EVENTS_LIMIT]
        )


def _fetch_user_submissions(user: User, *, limit: int = SESSIONS_SUMMARY_LIMIT) -> list[Submission]:
    with scopes_disabled():
        return list(
            Submission.objects.filter(speakers=user)
            .exclude(state=SubmissionStates.DELETED)
            .select_related('event', 'event__organizer', 'submission_type')
            .order_by('-event__date_from', '-created')[:limit]
        )


def _fetch_upcoming_active_submissions(user: User, *, cutoff: datetime) -> list[Submission]:
    with scopes_disabled():
        return list(
            Submission.objects.filter(speakers=user)
            .exclude(state__in=_INACTIVE_SUBMISSION_STATES)
            .filter(_upcoming_related_event_q(cutoff))
            .select_related('event', 'event__organizer', 'submission_type')
            .prefetch_related('event___settings_objects')
            .order_by('event__date_from', 'pk')[:PERSONAL_EVENTS_LIMIT]
        )


def _build_attention_items(
    request: HttpRequest,
    *,
    has_verified_email: bool,
    cutoff: datetime,
    profile_ctx: dict[str, Any],
) -> list[dict[str, Any]]:
    """Build actionable attention items ordered by urgency; hidden when empty."""
    user = request.user
    items: list[dict[str, Any]] = []

    # 1. Pending payments for upcoming attendee orders (verified email only).
    if has_verified_email:
        with scopes_disabled():
            pending_orders = list(
                Order.objects.filter(
                    email__iexact=user.email,
                    status=Order.STATUS_PENDING,
                    require_approval=False,
                )
                .filter(_upcoming_related_event_q(cutoff))
                .select_related('event', 'event__organizer')
                .order_by('event__date_from', 'expires')[:ATTENTION_PER_CATEGORY_LIMIT]
            )
        for order in pending_orders:
            with scope(event=order.event):
                items.append(
                    {
                        'category': 'payment',
                        'category_label': str(_('Attendee')),
                        'tone': 'warning',
                        'icon': 'credit-card',
                        'title': str(_('Payment pending')),
                        'event_name': str(order.event.name),
                        'description': str(
                            _('Order %(code)s is waiting for payment to confirm your ticket.')
                            % {'code': order.code}
                        ),
                        'action_label': str(_('Complete payment')),
                        'action_url': _order_detail_url(order),
                    }
                )

    # 2. Accepted speaker sessions awaiting confirmation (upcoming events only).
    with scopes_disabled():
        unconfirmed_submissions = list(
            Submission.objects.filter(
                speakers=user,
                state=SubmissionStates.ACCEPTED,
            )
            .filter(_upcoming_related_event_q(cutoff))
            .select_related('event', 'event__organizer')
            .order_by('event__date_from', 'pk')[:ATTENTION_PER_CATEGORY_LIMIT]
        )
    for submission in unconfirmed_submissions:
        with scope(event=submission.event):
            items.append(
                {
                    'category': 'session',
                    'category_label': str(_('Speaker')),
                    'tone': 'accent',
                    'icon': 'microphone',
                    'title': str(_('Session confirmation required')),
                    'event_name': str(submission.event.name),
                    'description': str(
                        _('Confirm your accepted session "%(title)s".') % {'title': submission.title}
                    ),
                    'action_label': str(_('Confirm session')),
                    'action_url': _submission_detail_url(submission),
                }
            )

    # 3. Organiser orders awaiting approval (permission-gated to can_view_orders).
    with scopes_disabled():
        order_events_qs = user.get_events_with_permission('can_view_orders', request).filter(
            _upcoming_event_q(cutoff)
        )
        approval_rows = list(
            Order.objects.filter(
                event__in=order_events_qs,
                status=Order.STATUS_PENDING,
                require_approval=True,
            )
            .values('event_id', 'event__name', 'event__slug', 'event__organizer__slug')
            .annotate(pending_count=Count('pk'))
            .order_by('-pending_count', 'event__name')[:ATTENTION_PER_CATEGORY_LIMIT]
        )
    for row in approval_rows:
        count = row['pending_count']
        orders_url = _safe_reverse(
            'control:event.orders',
            organizer=row['event__organizer__slug'],
            event=row['event__slug'],
        )
        if orders_url:
            orders_url = f'{orders_url}?status=n'
        items.append(
            {
                'category': 'approval',
                'category_label': str(_('Organiser')),
                'tone': 'primary',
                'icon': 'check-square-o',
                'title': str(_('Orders awaiting approval')),
                'event_name': str(row['event__name']),
                'description': ngettext(
                    '%(count)d order requires organiser approval.',
                    '%(count)d orders require organiser approval.',
                    count,
                )
                % {'count': count},
                'action_label': str(_('Review orders')),
                'action_url': orders_url or _safe_reverse('eventyay_common:events'),
            }
        )

    # 4. Incomplete account profile.
    if profile_ctx.get('profile_incomplete'):
        items.append(
            {
                'category': 'profile',
                'category_label': str(_('Account')),
                'tone': 'muted',
                'icon': 'user',
                'title': str(_('Complete your profile')),
                'event_name': str(_('Account settings')),
                'description': profile_ctx['profile_incomplete_message'],
                'action_label': str(_('Edit profile')),
                'action_url': profile_ctx['edit_profile_url'],
            }
        )

    return items


def _build_next_up_card(
    request: HttpRequest,
    *,
    upcoming_orders: list[Order],
    upcoming_submissions: list[Submission],
    upcoming_managed_events: list[Event],
    review_only_ids: frozenset[int],
) -> dict[str, Any] | None:
    """Select the single soonest upcoming event across all user roles."""
    candidates: dict[int, dict[str, Any]] = {}

    def _ensure_entry(event: Event) -> dict[str, Any]:
        entry = candidates.get(event.pk)
        if entry is None:
            entry = {
                'event': event,
                'roles': [],
                'order': None,
                'submission': None,
                'managed': False,
                'review_only': event.pk in review_only_ids,
            }
            candidates[event.pk] = entry
        return entry

    for order in upcoming_orders:
        entry = _ensure_entry(order.event)
        if 'attendee' not in entry['roles']:
            entry['roles'].append('attendee')
        if entry['order'] is None:
            entry['order'] = order

    for submission in upcoming_submissions:
        entry = _ensure_entry(submission.event)
        if 'speaker' not in entry['roles']:
            entry['roles'].append('speaker')
        if entry['submission'] is None:
            entry['submission'] = submission

    for event in upcoming_managed_events:
        entry = _ensure_entry(event)
        entry['managed'] = True
        role_key = 'reviewer' if entry['review_only'] else 'organiser'
        if role_key not in entry['roles']:
            entry['roles'].append(role_key)

    if not candidates:
        return None

    def _sort_key(item: dict[str, Any]) -> tuple[datetime, int]:
        ev = item['event']
        return (ev.date_from or now(), ev.pk)

    chosen = min(candidates.values(), key=_sort_key)
    event = chosen['event']

    with scope(event=event):
        primary_action: dict[str, str]
        secondary_action: dict[str, str] | None = None
        status_badge: dict[str, str]
        primary_role_key: str

        if chosen['order'] is not None:
            order = chosen['order']
            primary_role_key = 'attendee'
            status_badge = _order_status_badge(order)
            primary_action = {
                'label': str(_('Complete payment'))
                if order.status == Order.STATUS_PENDING and not order.require_approval
                else str(_('View ticket')),
                'url': _order_detail_url(order),
            }
            event_public_url = _safe_event_url(event, 'presale:event.index')
            if chosen['submission'] is not None:
                secondary_action = {
                    'label': str(_('View session')),
                    'url': _submission_detail_url(chosen['submission']),
                }
            elif chosen['managed']:
                secondary_action = {
                    'label': str(_('Review submissions')) if chosen['review_only'] else str(_('Manage event')),
                    'url': managed_event_entry_url(event, review_only=chosen['review_only']),
                }
            elif event_public_url:
                secondary_action = {
                    'label': str(_('Event page')),
                    'url': event_public_url,
                }
        elif chosen['submission'] is not None:
            submission = chosen['submission']
            primary_role_key = 'speaker'
            status_badge = _submission_status_badge(submission)
            primary_action = {
                'label': str(_('Confirm session'))
                if submission.state == SubmissionStates.ACCEPTED
                else str(_('View session')),
                'url': _submission_detail_url(submission),
            }
            if chosen['managed']:
                secondary_action = {
                    'label': str(_('Review submissions')) if chosen['review_only'] else str(_('Manage event')),
                    'url': managed_event_entry_url(event, review_only=chosen['review_only']),
                }
            else:
                event_public_url = _safe_event_url(event, 'presale:event.index')
                if event_public_url:
                    secondary_action = {
                        'label': str(_('Event page')),
                        'url': event_public_url,
                    }
        else:
            primary_role_key = 'reviewer' if chosen['review_only'] else 'organiser'
            status_badge = _managed_event_status_badge(event)
            entry_url = managed_event_entry_url(event, review_only=chosen['review_only'])
            primary_action = {
                'label': str(_('Review submissions')) if chosen['review_only'] else str(_('Manage event')),
                'url': entry_url,
            }
            event_public_url = _safe_event_url(event, 'presale:event.index')
            if event_public_url and event.live and event.is_public:
                secondary_action = {
                    'label': str(_('Public page')),
                    'url': event_public_url,
                }

        return {
            'name': str(event.name),
            'organizer_name': str(event.organizer.name) if event.organizer_id else '',
            'image_url': event.preview_image_url_with_fallback or '',
            'date_range': _event_date_range(event),
            'time_label': _event_time_label(event),
            'location': _event_location_label(event),
            'role_badges': [_role_badge(primary_role_key)],
            'status_badge': status_badge,
            'primary_action': primary_action,
            'secondary_action': secondary_action,
        }


def _build_personal_upcoming_cards(
    *,
    upcoming_orders: list[Order],
    upcoming_submissions: list[Submission],
    managed_event_ids: set[int],
) -> list[dict[str, Any]]:
    """Build event cards for upcoming events where user is Attendee/Speaker only."""
    by_event: dict[int, dict[str, Any]] = {}

    for order in upcoming_orders:
        if order.event_id in managed_event_ids:
            continue
        entry = by_event.setdefault(
            order.event_id,
            {'event': order.event, 'roles': [], 'order': None, 'submission': None},
        )
        if 'attendee' not in entry['roles']:
            entry['roles'].append('attendee')
        if entry['order'] is None:
            entry['order'] = order

    for submission in upcoming_submissions:
        if submission.event_id in managed_event_ids:
            continue
        entry = by_event.setdefault(
            submission.event_id,
            {'event': submission.event, 'roles': [], 'order': None, 'submission': None},
        )
        if 'speaker' not in entry['roles']:
            entry['roles'].append('speaker')
        if entry['submission'] is None:
            entry['submission'] = submission

    ordered = sorted(by_event.values(), key=lambda item: (item['event'].date_from or now(), item['event'].pk))
    cards: list[dict[str, Any]] = []
    for item in ordered[:PERSONAL_EVENTS_LIMIT]:
        event = item['event']
        with scope(event=event):
            card = _base_event_card(event)
            if item['order'] is not None:
                order = item['order']
                card['role_badges'] = [_role_badge('attendee')]
                card['url'] = _order_detail_url(order)
                card['badges'] = [_order_status_badge(order)]
                card['primary_action'] = {
                    'label': str(_('View ticket')),
                    'url': card['url'],
                }
            else:
                submission = item['submission']
                card['role_badges'] = [_role_badge('speaker')]
                card['url'] = _submission_detail_url(submission)
                card['badges'] = [_submission_status_badge(submission)]
                card['primary_action'] = {
                    'label': str(_('Confirm session'))
                    if submission.state == SubmissionStates.ACCEPTED
                    else str(_('View session')),
                    'url': card['url'],
                }
            cards.append(card)
    return cards


def _build_tickets_summary(orders: list[Order]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for order in orders:
        with scope(event=order.event):
            rows.append(
                {
                    'code': order.code,
                    'event_name': str(order.event.name),
                    'date_range': _event_date_range(order.event),
                    'status_badge': _order_status_badge(order),
                    'url': _order_detail_url(order),
                }
            )
    return rows


def _build_sessions_summary(submissions: list[Submission]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for submission in submissions:
        with scope(event=submission.event):
            rows.append(
                {
                    'title': submission.title,
                    'event_name': str(submission.event.name),
                    'submission_type': str(submission.submission_type.name) if submission.submission_type_id else '',
                    'status_badge': _submission_status_badge(submission),
                    'url': _submission_detail_url(submission),
                }
            )
    return rows


def _build_organising_summary(
    upcoming_managed_events: list[Event],
    *,
    review_only_ids: frozenset[int],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for event in upcoming_managed_events[:TICKETS_SUMMARY_LIMIT]:
        is_review_only = event.pk in review_only_ids
        with scope(event=event):
            rows.append(
                {
                    'name': str(event.name),
                    'date_range': _event_date_range(event),
                    'location': _event_location_label(event),
                    'status_badge': _managed_event_status_badge(event),
                    'url': managed_event_entry_url(event, review_only=is_review_only),
                }
            )
    return rows


def _build_organiser_spaces(user: User) -> list[dict[str, Any]]:
    organizers = list(
        Organizer.objects.filter(teams__members=user)
        .distinct()
        .order_by('name')[:ORGANISER_SPACES_LIMIT]
    )
    return [
        {
            'name': str(org.name),
            'slug': org.slug,
            'url': _safe_reverse('eventyay_common:organizer.dashboard', organizer=org.slug),
        }
        for org in organizers
    ]


def _build_recent_activity(
    *,
    orders: list[Order],
    submissions: list[Submission],
    upcoming_managed_events: list[Event],
    review_only_ids: frozenset[int],
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []

    for order in orders[:RECENT_ACTIVITY_LIMIT]:
        with scope(event=order.event):
            badge = _order_status_badge(order)
            entries.append(
                {
                    'timestamp': order.datetime,
                    'icon': 'ticket',
                    'tone': badge['tone'],
                    'title': str(_('Order %(code)s') % {'code': order.code}),
                    'subtitle': f'{order.event.name} · {badge["label"]}',
                    'url': _order_detail_url(order),
                }
            )

    for submission in submissions[:RECENT_ACTIVITY_LIMIT]:
        with scope(event=submission.event):
            badge = _submission_status_badge(submission)
            entries.append(
                {
                    'timestamp': submission.created,
                    'icon': 'microphone',
                    'tone': badge['tone'],
                    'title': submission.title,
                    'subtitle': f'{submission.event.name} · {badge["label"]}',
                    'url': _submission_detail_url(submission),
                }
            )

    for event in upcoming_managed_events[:RECENT_ACTIVITY_LIMIT]:
        if event.date_from is None:
            continue
        is_review_only = event.pk in review_only_ids
        with scope(event=event):
            entries.append(
                {
                    'timestamp': event.date_from,
                    'icon': 'calendar',
                    'tone': 'warning' if is_review_only else 'success',
                    'title': str(event.name),
                    'subtitle': str(_('Reviewer')) if is_review_only else str(_('Organiser')),
                    'url': managed_event_entry_url(event, review_only=is_review_only),
                }
            )

    entries.sort(key=lambda item: item['timestamp'], reverse=True)
    return entries[:RECENT_ACTIVITY_LIMIT]


def build_role_aware_dashboard_context(request: HttpRequest, annotated_qs_factory) -> dict[str, Any]:
    """Build the unified role-aware context for the common user dashboard."""
    user = request.user
    cutoff = _today_start()
    has_verified_email = user_has_verified_email(user)

    base_ctx = build_organiser_dashboard_context(request, annotated_qs_factory)
    profile_ctx = build_profile_prompt_context(user)

    orders = _fetch_user_orders(user, has_verified_email=has_verified_email)
    upcoming_orders = _fetch_upcoming_active_orders(user, has_verified_email=has_verified_email, cutoff=cutoff)
    submissions = _fetch_user_submissions(user)
    upcoming_submissions = _fetch_upcoming_active_submissions(user, cutoff=cutoff)

    with scopes_disabled():
        upcoming_managed_qs = (
            annotated_qs_factory(request, lazy=True)
            .filter(Q(has_subevents=False) & _upcoming_event_q(cutoff))
            .select_related('organizer')
            .prefetch_related('_settings_objects')
            .order_by('date_from', 'order_to', 'pk')
        )
        upcoming_managed_events = list(upcoming_managed_qs[:PERSONAL_EVENTS_LIMIT])

    review_only_ids = review_only_event_ids(user, upcoming_managed_events, request)

    # Enrich organiser event cards with a single primary role badge while keeping Tickets/Talks/Video module buttons.
    managed_event_ids = {ev.pk for ev in upcoming_managed_events}

    upcoming_managed_by_name = {str(ev.name): ev for ev in upcoming_managed_events}
    for card in base_ctx['upcoming_events']:
        matched_event = upcoming_managed_by_name.get(card['name'])
        if matched_event is not None and matched_event.pk in review_only_ids:
            card['role_badges'] = [_role_badge('reviewer')]
        else:
            card['role_badges'] = [_role_badge('organiser')]

    personal_upcoming_events = _build_personal_upcoming_cards(
        upcoming_orders=upcoming_orders,
        upcoming_submissions=upcoming_submissions,
        managed_event_ids=managed_event_ids,
    )

    all_upcoming_events = list(base_ctx['upcoming_events']) + personal_upcoming_events

    attention_items = _build_attention_items(
        request,
        has_verified_email=has_verified_email,
        cutoff=cutoff,
        profile_ctx=profile_ctx,
    )
    next_up = _build_next_up_card(
        request,
        upcoming_orders=upcoming_orders,
        upcoming_submissions=upcoming_submissions,
        upcoming_managed_events=upcoming_managed_events,
        review_only_ids=review_only_ids,
    )
    my_tickets = _build_tickets_summary(orders)
    my_sessions = _build_sessions_summary(submissions)
    organising_events = _build_organising_summary(
        upcoming_managed_events,
        review_only_ids=review_only_ids,
    )
    organiser_spaces = _build_organiser_spaces(user)
    recent_activity = _build_recent_activity(
        orders=orders,
        submissions=submissions,
        upcoming_managed_events=upcoming_managed_events,
        review_only_ids=review_only_ids,
    )

    has_attendee_role = bool(my_tickets)
    has_speaker_role = bool(my_sessions)
    has_organiser_role = bool(
        base_ctx['upcoming_events']
        or base_ctx['past_events']
        or base_ctx['series_events']
        or organiser_spaces
        or base_ctx['can_create_event']
    )

    active_roles: list[dict[str, str]] = []
    if has_attendee_role:
        active_roles.append(_role_badge('attendee'))
    if has_speaker_role:
        active_roles.append(_role_badge('speaker'))
    if has_organiser_role:
        all_review_only = (
            upcoming_managed_events
            and all(ev.pk in review_only_ids for ev in upcoming_managed_events)
            and not organiser_spaces
        )
        if all_review_only:
            active_roles.append(_role_badge('reviewer'))
        else:
            active_roles.append(_role_badge('organiser'))

    base_ctx.update(
        {
            'active_roles': active_roles,
            'has_attendee_role': has_attendee_role,
            'has_speaker_role': has_speaker_role,
            'has_organiser_role': has_organiser_role,
            'next_up': next_up,
            'attention_items': attention_items,
            'attention_count': len(attention_items),
            'all_upcoming_events': all_upcoming_events,
            'my_tickets': my_tickets,
            'my_sessions': my_sessions,
            'organising_events': organising_events,
            'organiser_spaces': organiser_spaces,
            'recent_activity': recent_activity,
            'orders_url': _safe_reverse('eventyay_common:orders'),
            'sessions_url': _safe_reverse('eventyay_common:sessions'),
            'organizers_url': _safe_reverse('eventyay_common:organizers'),
            'create_event_url': _safe_reverse('eventyay_common:events.add'),
        }
    )
    return base_ctx
