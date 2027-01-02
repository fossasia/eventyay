"""Role-aware context builders for the common personal event dashboard (#5141)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, TypedDict
from zoneinfo import ZoneInfo

from allauth.account.models import EmailAddress
from django.db.models import Count, Exists, Min, OuterRef, Prefetch, Q, Subquery
from django.db.models.functions import Coalesce
from django.http import HttpRequest
from django.urls import NoReverseMatch, reverse
from django.utils.formats import date_format
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Event, Order, OrderPosition, Organizer, SubEvent, Submission, User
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
from eventyay.helpers.daterange import daterange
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
    SubmissionStates.DRAFT,
)


class BadgeDict(TypedDict):
    label: str
    tone: str


class ActionLinkDict(TypedDict):
    label: str
    url: str


class ProfilePromptDict(TypedDict):
    profile_incomplete: bool
    profile_incomplete_message: str
    edit_profile_url: str


class AttentionItemDict(TypedDict):
    category: str
    category_label: str
    tone: str
    icon: str
    title: str
    event_name: str
    description: str
    action_label: str
    action_url: str


class NextUpDict(TypedDict):
    name: str
    organizer_name: str
    image_url: str
    date_range: str
    time_label: str
    location: str
    role_badges: list[BadgeDict]
    status_badge: BadgeDict
    primary_action: ActionLinkDict
    secondary_action: ActionLinkDict | None


class TicketSummaryDict(TypedDict):
    code: str
    event_name: str
    date_range: str
    status_badge: BadgeDict
    url: str


class SessionSummaryDict(TypedDict):
    title: str
    event_name: str
    submission_type: str
    status_badge: BadgeDict
    url: str


class OrganisingEventDict(TypedDict):
    name: str
    date_range: str
    location: str
    status_badge: BadgeDict
    url: str


class OrganiserSpaceDict(TypedDict):
    name: str
    slug: str
    url: str


class ActivityEntryDict(TypedDict):
    timestamp: datetime
    icon: str
    tone: str
    title: str
    subtitle: str
    url: str


class _NextUpCandidate(TypedDict):
    event: Event
    sort_date: datetime
    subevent: SubEvent | None
    order: Order | None
    submission: Submission | None
    managed: bool
    review_only: bool


class _PersonalEventGroup(TypedDict):
    event: Event
    sort_date: datetime
    subevent: SubEvent | None
    order: Order | None
    submission: Submission | None


def user_has_verified_email(user: User | None) -> bool:
    """Return True when ``user`` has a verified allauth email matching ``user.email``."""
    if not user or not user.is_authenticated or not user.email:
        return False
    return EmailAddress.objects.filter(
        user=user,
        email__iexact=user.email,
        verified=True,
    ).exists()


def _upcoming_cutoffs() -> tuple[datetime, datetime]:
    """Return ``(now_dt, today_start)`` for upcoming-event filtering.

    Events with an explicit ``date_to`` must end at or after ``now_dt`` so events
    that finished earlier today are excluded. Events without ``date_to`` use
    ``today_start`` so an in-progress same-day event remains visible.
    """
    now_dt = now()
    today_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    return now_dt, today_start


def _upcoming_single_event_q(now_dt: datetime, today_start: datetime) -> Q:
    return Q(date_to__gte=now_dt) | Q(date_to__isnull=True, date_from__gte=today_start)


def _upcoming_subevent_q(now_dt: datetime, today_start: datetime) -> Q:
    return Q(date_to__gte=now_dt) | Q(date_to__isnull=True, date_from__gte=today_start)


def _upcoming_event_q(now_dt: datetime, today_start: datetime) -> Q:
    upcoming_subevents = SubEvent.objects.filter(event_id=OuterRef('pk')).filter(
        _upcoming_subevent_q(now_dt, today_start)
    )
    return (Q(has_subevents=False) & _upcoming_single_event_q(now_dt, today_start)) | (
        Q(has_subevents=True) & Exists(upcoming_subevents)
    )


def _upcoming_related_event_q(now_dt: datetime, today_start: datetime) -> Q:
    return Q(event__date_to__gte=now_dt) | Q(event__date_to__isnull=True, event__date_from__gte=today_start)


def _upcoming_order_positions_qs(now_dt: datetime, today_start: datetime):
    return OrderPosition.objects.filter(
        canceled=False,
        subevent__isnull=False,
    ).filter(
        Q(subevent__date_to__gte=now_dt)
        | Q(subevent__date_to__isnull=True, subevent__date_from__gte=today_start)
    )


def _upcoming_order_q(now_dt: datetime, today_start: datetime) -> Q:
    upcoming_positions = _upcoming_order_positions_qs(now_dt, today_start).filter(order_id=OuterRef('pk'))
    return (Q(event__has_subevents=False) & _upcoming_related_event_q(now_dt, today_start)) | (
        Q(event__has_subevents=True) & Exists(upcoming_positions)
    )


def _annotate_order_effective_date(qs, now_dt: datetime, today_start: datetime):
    next_subevent_from = Subquery(
        _upcoming_order_positions_qs(now_dt, today_start)
        .filter(order_id=OuterRef('pk'))
        .order_by('subevent__date_from', 'pk')
        .values('subevent__date_from')[:1]
    )
    return qs.annotate(effective_date_from=Coalesce(next_subevent_from, 'event__date_from'))


def _order_upcoming_subevent(order: Order) -> SubEvent | None:
    if not order.event.has_subevents:
        return None
    upcoming_positions = getattr(order, '_upcoming_positions', None)
    if not upcoming_positions:
        return None
    return upcoming_positions[0].subevent


def _occurrence_date_range(event: Event, subevent: SubEvent | None = None) -> str:
    if subevent is None:
        return _event_date_range(event)
    tzname = event.settings.get('timezone') or event.timezone or 'UTC'
    tz = ZoneInfo(str(tzname))
    if subevent.date_to:
        return daterange(subevent.date_from.astimezone(tz), subevent.date_to.astimezone(tz))
    return date_format(subevent.date_from.astimezone(tz), 'DATE_FORMAT')


def _occurrence_time_label(event: Event, subevent: SubEvent | None = None) -> str:
    if subevent is None:
        return _event_time_label(event)
    tzname = event.settings.get('timezone') or event.timezone or 'UTC'
    tz = ZoneInfo(str(tzname))
    if not subevent.date_from:
        return ''
    return date_format(subevent.date_from.astimezone(tz), 'TIME_FORMAT')


def _occurrence_location_label(event: Event, subevent: SubEvent | None = None) -> str:
    if subevent is not None:
        sub_location = str(subevent.location or '').strip()
        if sub_location:
            return sub_location.splitlines()[0]
    return _event_location_label(event)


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


def _order_status_badge(order: Order) -> BadgeDict:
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


def _order_primary_action_label(order: Order) -> str:
    if order.status == Order.STATUS_PENDING and not order.require_approval:
        return str(_('Complete payment'))
    return str(_('View ticket'))


def _submission_status_badge(submission: Submission) -> BadgeDict:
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
    if state == SubmissionStates.CANCELED:
        return {'label': str(_('Canceled')), 'tone': 'muted'}
    if state == SubmissionStates.WITHDRAWN:
        return {'label': str(_('Withdrawn')), 'tone': 'muted'}
    return {'label': str(submission.get_state_display()), 'tone': 'muted'}


def _managed_event_status_badge(event: Event) -> BadgeDict:
    if event.live:
        return {'label': str(_('Live')), 'tone': 'success'}
    return {'label': str(_('Draft')), 'tone': 'muted'}


def _role_badge(role_key: str) -> BadgeDict:
    mapping: dict[str, BadgeDict] = {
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


def _submission_confirm_url(submission: Submission) -> str:
    return _safe_reverse(
        'cfp:event.user.submission.confirm',
        organizer=submission.event.organizer.slug,
        event=submission.event.slug,
        code=submission.code,
    ) or _submission_detail_url(submission)


def _submission_action_url(submission: Submission) -> str:
    if submission.state == SubmissionStates.ACCEPTED:
        return _submission_confirm_url(submission)
    return _submission_detail_url(submission)


def _fetch_user_orders(user: User, *, has_verified_email: bool, limit: int = TICKETS_SUMMARY_LIMIT) -> list[Order]:
    if not has_verified_email:
        return []
    with scopes_disabled():
        return list(
            Order.objects.filter(email__iexact=user.email)
            .select_related('event', 'event__organizer')
            .order_by('-datetime')[:limit]
        )


def _fetch_upcoming_active_orders(
    user: User,
    *,
    has_verified_email: bool,
    now_dt: datetime,
    today_start: datetime,
) -> list[Order]:
    """Return one representative upcoming active order per distinct event (up to limit)."""
    if not has_verified_email:
        return []
    with scopes_disabled():
        base_qs = _annotate_order_effective_date(
            Order.objects.filter(email__iexact=user.email)
            .exclude(status__in=_INACTIVE_ORDER_STATUSES)
            .filter(_upcoming_order_q(now_dt, today_start)),
            now_dt,
            today_start,
        )
        event_rows = list(
            base_qs.values('event_id')
            .annotate(earliest_date=Min('effective_date_from'))
            .order_by('earliest_date', 'event_id')[:PERSONAL_EVENTS_LIMIT]
        )
        event_ids = [row['event_id'] for row in event_rows]
        if not event_ids:
            return []

        upcoming_positions_prefetch = Prefetch(
            'positions',
            queryset=_upcoming_order_positions_qs(now_dt, today_start)
            .select_related('subevent')
            .order_by('subevent__date_from', 'pk'),
            to_attr='_upcoming_positions',
        )
        candidates = list(
            base_qs.filter(event_id__in=event_ids)
            .select_related('event', 'event__organizer')
            .prefetch_related('event___settings_objects', upcoming_positions_prefetch)
            .order_by('effective_date_from', 'datetime', 'pk')
        )

    representative: list[Order] = []
    seen_events: set[int] = set()
    for order in candidates:
        if order.event_id in seen_events:
            continue
        seen_events.add(order.event_id)
        representative.append(order)
    return representative


def _fetch_user_submissions(user: User, *, limit: int = SESSIONS_SUMMARY_LIMIT) -> list[Submission]:
    with scopes_disabled():
        return list(
            Submission.all_objects.filter(speakers=user)
            .exclude(state=SubmissionStates.DELETED)
            .select_related('event', 'event__organizer', 'submission_type')
            .order_by('-event__date_from', '-created')[:limit]
        )


def _fetch_recent_submissions(user: User, *, limit: int = RECENT_ACTIVITY_LIMIT) -> list[Submission]:
    with scopes_disabled():
        return list(
            Submission.all_objects.filter(speakers=user)
            .exclude(state=SubmissionStates.DELETED)
            .select_related('event', 'event__organizer', 'submission_type')
            .order_by('-created', '-pk')[:limit]
        )


def _fetch_upcoming_active_submissions(
    user: User,
    *,
    now_dt: datetime,
    today_start: datetime,
) -> list[Submission]:
    """Return one representative upcoming active submission per distinct event (up to limit)."""
    with scopes_disabled():
        base_qs = (
            Submission.all_objects.filter(speakers=user)
            .exclude(state__in=_INACTIVE_SUBMISSION_STATES)
            .filter(_upcoming_related_event_q(now_dt, today_start))
        )
        event_rows = list(
            base_qs.values('event_id')
            .annotate(earliest_date=Min('event__date_from'))
            .order_by('earliest_date', 'event_id')[:PERSONAL_EVENTS_LIMIT]
        )
        event_ids = [row['event_id'] for row in event_rows]
        if not event_ids:
            return []

        candidates = list(
            base_qs.filter(event_id__in=event_ids)
            .select_related('event', 'event__organizer', 'submission_type')
            .prefetch_related('event___settings_objects')
            .order_by('event__date_from', 'pk')
        )

    representative: list[Submission] = []
    seen_events: set[int] = set()
    for submission in candidates:
        if submission.event_id in seen_events:
            continue
        seen_events.add(submission.event_id)
        representative.append(submission)
    return representative


def _build_attention_items(
    request: HttpRequest,
    *,
    has_verified_email: bool,
    now_dt: datetime,
    today_start: datetime,
    profile_ctx: ProfilePromptDict,
) -> list[AttentionItemDict]:
    """Build actionable attention items ordered by urgency; hidden when empty."""
    user = request.user
    items: list[AttentionItemDict] = []

    # 1. Pending payments for upcoming attendee orders (verified email only, series-aware).
    if has_verified_email:
        with scopes_disabled():
            pending_orders = list(
                _annotate_order_effective_date(
                    Order.objects.filter(
                        email__iexact=user.email,
                        status=Order.STATUS_PENDING,
                        require_approval=False,
                    ).filter(_upcoming_order_q(now_dt, today_start)),
                    now_dt,
                    today_start,
                )
                .select_related('event', 'event__organizer')
                .order_by('effective_date_from', 'expires')[:ATTENTION_PER_CATEGORY_LIMIT]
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
            .filter(_upcoming_related_event_q(now_dt, today_start))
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
                    'action_url': _submission_confirm_url(submission),
                }
            )

    # 3. Organiser orders awaiting approval (permission-gated to can_view_orders, series-aware).
    with scopes_disabled():
        order_events_qs = user.get_events_with_permission('can_view_orders', request).filter(
            _upcoming_event_q(now_dt, today_start)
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
            orders_url = f'{orders_url}?status=pa'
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
    if profile_ctx['profile_incomplete']:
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
    *,
    upcoming_orders: list[Order],
    upcoming_submissions: list[Submission],
    upcoming_managed_events: list[Event],
    review_only_ids: frozenset[int],
    now_dt: datetime,
) -> NextUpDict | None:
    """Select the single soonest upcoming event across all user roles."""
    candidates: dict[int, _NextUpCandidate] = {}

    def _ensure_entry(event: Event, sort_date: datetime, subevent: SubEvent | None = None) -> _NextUpCandidate:
        entry = candidates.get(event.pk)
        if entry is None:
            entry = {
                'event': event,
                'sort_date': sort_date,
                'subevent': subevent,
                'order': None,
                'submission': None,
                'managed': False,
                'review_only': event.pk in review_only_ids,
            }
            candidates[event.pk] = entry
        elif sort_date < entry['sort_date']:
            entry['sort_date'] = sort_date
            if subevent is not None:
                entry['subevent'] = subevent
        return entry

    for order in upcoming_orders:
        subevent = _order_upcoming_subevent(order)
        sort_date = getattr(order, 'effective_date_from', None) or order.event.date_from or now_dt
        entry = _ensure_entry(order.event, sort_date, subevent)
        if entry['order'] is None:
            entry['order'] = order
            if subevent is not None:
                entry['subevent'] = subevent

    for submission in upcoming_submissions:
        sort_date = submission.event.date_from or now_dt
        entry = _ensure_entry(submission.event, sort_date)
        if entry['submission'] is None:
            entry['submission'] = submission

    for event in upcoming_managed_events:
        sort_date = event.date_from or now_dt
        entry = _ensure_entry(event, sort_date)
        entry['managed'] = True

    if not candidates:
        return None

    chosen = min(candidates.values(), key=lambda item: (item['sort_date'], item['event'].pk))
    event = chosen['event']
    subevent = chosen['subevent']

    with scope(event=event):
        primary_action: ActionLinkDict
        secondary_action: ActionLinkDict | None = None
        status_badge: BadgeDict
        primary_role_key: str

        if chosen['order'] is not None:
            order = chosen['order']
            primary_role_key = 'attendee'
            status_badge = _order_status_badge(order)
            primary_action = {
                'label': _order_primary_action_label(order),
                'url': _order_detail_url(order),
            }
            event_public_url = _safe_event_url(event, 'presale:event.index')
            if chosen['submission'] is not None:
                secondary_action = {
                    'label': str(_('Confirm session'))
                    if chosen['submission'].state == SubmissionStates.ACCEPTED
                    else str(_('View session')),
                    'url': _submission_action_url(chosen['submission']),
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
                'url': _submission_action_url(submission),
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
            'date_range': _occurrence_date_range(event, subevent),
            'time_label': _occurrence_time_label(event, subevent),
            'location': _occurrence_location_label(event, subevent),
            'role_badges': [_role_badge(primary_role_key)],
            'status_badge': status_badge,
            'primary_action': primary_action,
            'secondary_action': secondary_action,
        }


def _build_personal_upcoming_cards(
    *,
    upcoming_orders: list[Order],
    upcoming_submissions: list[Submission],
    rendered_managed_ids: set[int],
    now_dt: datetime,
) -> list[dict[str, Any]]:
    """Build event cards for upcoming events not already rendered as managed cards."""
    by_event: dict[int, _PersonalEventGroup] = {}

    for order in upcoming_orders:
        if order.event_id in rendered_managed_ids:
            continue
        subevent = _order_upcoming_subevent(order)
        sort_date = getattr(order, 'effective_date_from', None) or order.event.date_from or now_dt
        entry = by_event.get(order.event_id)
        if entry is None:
            by_event[order.event_id] = {
                'event': order.event,
                'sort_date': sort_date,
                'subevent': subevent,
                'order': order,
                'submission': None,
            }

    for submission in upcoming_submissions:
        if submission.event_id in rendered_managed_ids:
            continue
        sort_date = submission.event.date_from or now_dt
        entry = by_event.get(submission.event_id)
        if entry is None:
            by_event[submission.event_id] = {
                'event': submission.event,
                'sort_date': sort_date,
                'subevent': None,
                'order': None,
                'submission': submission,
            }
        elif entry['submission'] is None:
            entry['submission'] = submission

    ordered = sorted(by_event.values(), key=lambda item: (item['sort_date'], item['event'].pk))
    cards: list[dict[str, Any]] = []
    for item in ordered[:PERSONAL_EVENTS_LIMIT]:
        event = item['event']
        subevent = item['subevent']
        with scope(event=event):
            card = _base_event_card(event)
            card['event_id'] = event.pk
            card['sort_date'] = item['sort_date']
            if subevent is not None:
                card['date_range'] = _occurrence_date_range(event, subevent)
                card['time_label'] = _occurrence_time_label(event, subevent)
                card['location'] = _occurrence_location_label(event, subevent)
            if item['order'] is not None:
                order = item['order']
                card['role_badges'] = [_role_badge('attendee')]
                card['url'] = _order_detail_url(order)
                card['badges'] = [_order_status_badge(order)]
                card['primary_action'] = {
                    'label': _order_primary_action_label(order),
                    'url': card['url'],
                }
            elif item['submission'] is not None:
                submission = item['submission']
                card['role_badges'] = [_role_badge('speaker')]
                card['url'] = _submission_action_url(submission)
                card['badges'] = [_submission_status_badge(submission)]
                card['primary_action'] = {
                    'label': str(_('Confirm session'))
                    if submission.state == SubmissionStates.ACCEPTED
                    else str(_('View session')),
                    'url': card['url'],
                }
            cards.append(card)
    return cards


def _build_tickets_summary(orders: list[Order]) -> list[TicketSummaryDict]:
    rows: list[TicketSummaryDict] = []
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


def _build_sessions_summary(submissions: list[Submission]) -> list[SessionSummaryDict]:
    rows: list[SessionSummaryDict] = []
    for submission in submissions:
        with scope(event=submission.event):
            rows.append(
                {
                    'title': submission.title,
                    'event_name': str(submission.event.name),
                    'submission_type': str(submission.submission_type.name) if submission.submission_type_id else '',
                    'status_badge': _submission_status_badge(submission),
                    'url': _submission_action_url(submission),
                }
            )
    return rows


def _build_organising_summary(
    upcoming_managed_events: list[Event],
    *,
    review_only_ids: frozenset[int],
) -> list[OrganisingEventDict]:
    rows: list[OrganisingEventDict] = []
    for event in upcoming_managed_events:
        if event.pk in review_only_ids:
            continue
        with scope(event=event):
            rows.append(
                {
                    'name': str(event.name),
                    'date_range': _event_date_range(event),
                    'location': _event_location_label(event),
                    'status_badge': _managed_event_status_badge(event),
                    'url': managed_event_entry_url(event, review_only=False),
                }
            )
        if len(rows) >= TICKETS_SUMMARY_LIMIT:
            break
    return rows


def _build_organiser_spaces(user: User, request: HttpRequest) -> list[OrganiserSpaceDict]:
    """Return organiser spaces where the user holds non-reviewer organiser/event permissions."""
    session_key = request.session.session_key if request is not None else None
    is_staff_session = user.has_active_staff_session(session_key)
    teams = list(user.teams.select_related('organizer'))
    by_org: dict[int, Organizer] = {}
    for team in teams:
        if is_staff_session or bool(team.permission_set() - {'is_reviewer'}):
            by_org[team.organizer_id] = team.organizer

    organizers = sorted(by_org.values(), key=lambda org: str(org.name).lower())[:ORGANISER_SPACES_LIMIT]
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
    recent_submissions: list[Submission],
) -> list[ActivityEntryDict]:
    """Build recent account activity using real creation/order timestamps only."""
    entries: list[ActivityEntryDict] = []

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

    for submission in recent_submissions[:RECENT_ACTIVITY_LIMIT]:
        with scope(event=submission.event):
            badge = _submission_status_badge(submission)
            entries.append(
                {
                    'timestamp': submission.created,
                    'icon': 'microphone',
                    'tone': badge['tone'],
                    'title': submission.title,
                    'subtitle': f'{submission.event.name} · {badge["label"]}',
                    'url': _submission_action_url(submission),
                }
            )

    entries.sort(key=lambda item: item['timestamp'], reverse=True)
    return entries[:RECENT_ACTIVITY_LIMIT]


def build_role_aware_dashboard_context(request: HttpRequest, annotated_qs_factory) -> dict[str, Any]:
    """Build the unified role-aware context for the common user dashboard."""
    user = request.user
    now_dt, today_start = _upcoming_cutoffs()
    has_verified_email = user_has_verified_email(user)

    base_ctx = build_organiser_dashboard_context(request, annotated_qs_factory)
    raw_profile = build_profile_prompt_context(user)
    profile_ctx: ProfilePromptDict = {
        'profile_incomplete': bool(raw_profile['profile_incomplete']),
        'profile_incomplete_message': str(raw_profile['profile_incomplete_message']),
        'edit_profile_url': str(raw_profile['edit_profile_url']),
    }

    orders = _fetch_user_orders(user, has_verified_email=has_verified_email)
    upcoming_orders = _fetch_upcoming_active_orders(
        user,
        has_verified_email=has_verified_email,
        now_dt=now_dt,
        today_start=today_start,
    )
    submissions = _fetch_user_submissions(user)
    recent_submissions = _fetch_recent_submissions(user)
    upcoming_submissions = _fetch_upcoming_active_submissions(
        user,
        now_dt=now_dt,
        today_start=today_start,
    )

    with scopes_disabled():
        upcoming_managed_qs = (
            annotated_qs_factory(request, lazy=True)
            .filter(Q(has_subevents=False) & _upcoming_single_event_q(now_dt, today_start))
            .select_related('organizer')
            .prefetch_related('_settings_objects')
            .order_by('date_from', 'order_to', 'pk')
        )
        upcoming_managed_events = list(upcoming_managed_qs[:PERSONAL_EVENTS_LIMIT])

    review_only_ids = review_only_event_ids(user, upcoming_managed_events, request)

    # Enrich rendered managed event cards by event ID (never by event name) while keeping module buttons.
    for card in base_ctx['upcoming_events']:
        event_id = card.get('event_id')
        if event_id in review_only_ids:
            card['role_badges'] = [_role_badge('reviewer')]
        else:
            card['role_badges'] = [_role_badge('organiser')]

    rendered_managed_ids = {
        card['event_id'] for card in base_ctx['upcoming_events'] if card.get('event_id') is not None
    }
    personal_upcoming_events = _build_personal_upcoming_cards(
        upcoming_orders=upcoming_orders,
        upcoming_submissions=upcoming_submissions,
        rendered_managed_ids=rendered_managed_ids,
        now_dt=now_dt,
    )

    all_upcoming_events = sorted(
        list(base_ctx['upcoming_events']) + personal_upcoming_events,
        key=lambda card: (card.get('sort_date') or now_dt, card.get('event_id', 0)),
    )

    attention_items = _build_attention_items(
        request,
        has_verified_email=has_verified_email,
        now_dt=now_dt,
        today_start=today_start,
        profile_ctx=profile_ctx,
    )
    next_up = _build_next_up_card(
        upcoming_orders=upcoming_orders,
        upcoming_submissions=upcoming_submissions,
        upcoming_managed_events=upcoming_managed_events,
        review_only_ids=review_only_ids,
        now_dt=now_dt,
    )
    my_tickets = _build_tickets_summary(orders)
    my_sessions = _build_sessions_summary(submissions)
    organising_events = _build_organising_summary(
        upcoming_managed_events,
        review_only_ids=review_only_ids,
    )
    organiser_spaces = _build_organiser_spaces(user, request)
    recent_activity = _build_recent_activity(
        orders=orders,
        recent_submissions=recent_submissions,
    )

    has_attendee_role = bool(my_tickets)
    has_speaker_role = bool(my_sessions)
    has_organiser_role = bool(
        organising_events
        or organiser_spaces
        or base_ctx['can_create_event']
    )
    has_managed_access = bool(
        has_organiser_role
        or base_ctx['upcoming_events']
        or base_ctx['past_events']
        or base_ctx['series_events']
    )

    active_roles: list[BadgeDict] = []
    if has_attendee_role:
        active_roles.append(_role_badge('attendee'))
    if has_speaker_role:
        active_roles.append(_role_badge('speaker'))
    if has_organiser_role:
        active_roles.append(_role_badge('organiser'))
    elif has_managed_access:
        active_roles.append(_role_badge('reviewer'))

    base_ctx.update(
        {
            'active_roles': active_roles,
            'has_attendee_role': has_attendee_role,
            'has_speaker_role': has_speaker_role,
            'has_organiser_role': has_organiser_role,
            'has_managed_access': has_managed_access,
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
            'search_events_url': _safe_reverse('presale:index'),
        }
    )
    return base_ctx
