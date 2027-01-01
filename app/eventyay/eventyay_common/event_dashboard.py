"""Permission-scoped, high-level summaries for the central event dashboard."""

from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.apps import apps
from django.db.models import Count, Q, Sum
from django.db.models.functions import TruncDate
from django.urls import reverse
from django.utils import formats
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django_scopes import scope

from eventyay.base.decimal import round_decimal
from eventyay.base.models import GlobalPluginConfig, Order, OrderPosition, OrderRefund, SubmissionStates
from eventyay.base.models.orders import CancellationRequest
from eventyay.common.permissions import is_admin_mode_active
from eventyay.control.signals import event_dashboard_components, nav_event_common
from eventyay.eventyay_common.utils import EventCreatedFor
from eventyay.helpers.plugin_enable import is_video_enabled
from eventyay.multidomain.urlreverse import build_absolute_uri
from eventyay.talk_rules.submission import speaker_profiles_for_user, submissions_for_user
from eventyay.talk_rules.tracks import get_allowed_tracks


RANGES = (('7', '7D'), ('30', '30D'), ('90', '3M'), ('365', '1Y'), ('all', _('All')))
KNOWN_COMPONENTS = frozenset({'socialmedia', 'teamshifts', 'exhibition'})
CHART_COLORS = ('#2185d0', '#16a34a', '#ca8a04', '#7c3aed', '#dc2626', '#64748b', '#0891b2')


def chart_distribution(rows):
    # Use the same real category totals for the legend and chart geometry.
    total = sum(row['value'] for row in rows)
    offset = 0
    result = []
    for index, row in enumerate(rows):
        if not row['value'] or not total:
            continue
        percent = 100 * row['value'] / total
        result.append(
            {
                **row,
                'color': CHART_COLORS[index % len(CHART_COLORS)],
                'arc': f'{percent:.5f} {100 - percent:.5f}',
                'offset': f'{-offset:.5f}',
                'bar_width': f'{percent:.5f}',
                'share': f'{percent:.0f}%',
            }
        )
        offset += percent
    return result


def metric(label, value, icon, url=None, tone='blue'):
    return {'label': label, 'value': value, 'icon': icon, 'url': url, 'tone': tone}


def component(label, icon, status, url=None, metrics=(), tone='blue'):
    return {**metric(label, status, icon, url, tone), 'metrics': metrics}


def action(label, count, description, icon, url, tone='warning'):
    return {
        'label': label,
        'count': count,
        'description': description,
        'icon': icon,
        'url': url,
        'tone': tone,
    }


def workflow_step(label, icon, phase, url=None, status=None):
    return {
        'label': label,
        'icon': icon,
        'phase': phase,
        'url': url,
        'status': status or {'done': _('Completed'), 'current': _('In progress'), 'todo': _('Upcoming')}[phase],
    }


def currency(value, event):
    return f'{formats.localize(round_decimal(value, event.currency))} {event.currency}'


def event_status(event, selected, current):
    if (selected.date_to or selected.date_from) < current:
        return _('Past'), 'muted'
    if event.live:
        if event.private_testmode or event.testmode:
            return _('Live (test mode)'), 'orange'
        return _('Live'), 'green'
    return _('Draft'), 'muted'


def shop_status(event, selected, current):
    if not event.tickets_published and not event.private_testmode_tickets_enabled and not event.testmode:
        return _('Disabled'), 'muted'
    if selected.effective_presale_start and selected.effective_presale_start > current:
        return _('Presale upcoming'), 'orange'
    if selected.presale_has_ended:
        return _('Sale over'), 'muted'
    status = event.ticket_component_presale_status
    if status['is_live']:
        return status['text'], 'green' if status['icon'] == 'fa-check-circle' else 'orange'
    return status['text'], 'muted'


def chart_series(rows, key, event=None, start=None, end=None):
    """Build an area series over consecutive recorded days, never filling gaps."""
    values = [(row['day'], row[key]) for row in rows if row['day'] and row[key] is not None]
    if not values:
        return {'points': [], 'areas': [], 'values': [], 'total': currency(Decimal('0'), event) if event else 0}
    first = min(start, values[0][0]) if start else values[0][0]
    last = max(end, values[-1][0]) if end else values[-1][0]
    span = max((last - first).days, 1)
    lo = min(0, *(v for _, v in values))
    hi = max(1, *(v for _, v in values))
    zero_y = 90 - 80 * float((0 - lo) / (hi - lo))
    points, groups = [], []
    previous = None
    for day, value in values:
        if previous is None or (day - previous).days != 1:
            groups.append([])
        x = 10 + 280 * (day - first).days / span
        y = 90 - 80 * float((value - lo) / (hi - lo))
        point = {
            'x': f'{x:.3f}',
            'y': f'{y:.3f}',
            'day': day,
            'value': currency(value, event) if event else value,
        }
        points.append(point)
        groups[-1].append(point)
        previous = day
    areas = []
    for group in groups:
        if len(group) < 2:
            continue
        # Horizontal tangent cubic interpolation, bounded between adjacent
        # measured values (no overshoot or interpolating across missing days).
        line = f'M {group[0]["x"]} {group[0]["y"]}'
        for left, right in zip(group, group[1:]):
            middle = (float(left['x']) + float(right['x'])) / 2
            line += f' C {middle:.3f} {left["y"]} {middle:.3f} {right["y"]} {right["x"]} {right["y"]}'
        areas.append(
            {
                'line': line,
                'fill': f'{line} L {group[-1]["x"]} {zero_y:.3f} L {group[0]["x"]} {zero_y:.3f} Z',
            }
        )
    return {
        'points': points,
        'areas': areas,
        'zero_y': f'{zero_y:.3f}',
        'axis_low': currency(lo, event) if event else lo,
        'axis_high': currency(hi, event) if event else hi,
        'first': first,
        'middle': first + timedelta(days=span // 2),
        'last': last,
        'total': currency(sum(v for _, v in values), event) if event else sum(v for _, v in values),
        'values': [(day, currency(value, event) if event else value) for day, value in values[-10:]],
    }


def ticket_summary(event, selected, cutoff, timezone):
    positions = OrderPosition.objects.filter(order__event=event)
    orders = event.orders.all()
    if selected:
        positions = positions.filter(subevent=selected)
        orders = orders.filter(all_positions__subevent=selected, all_positions__canceled=False).distinct()
    active = positions.filter(order__status__in=(Order.STATUS_PAID, Order.STATUS_PENDING))
    counts = active.filter(product__admission=True).aggregate(
        ordered=Count('pk'),
        paid=Count('pk', filter=Q(order__status=Order.STATUS_PAID)),
    )
    paid_orders = orders.filter(status=Order.STATUS_PAID)
    paid_positions = positions.filter(order__status=Order.STATUS_PAID)
    revenue = (
        paid_positions.aggregate(total=Sum('price'))['total']
        if selected
        else paid_orders.aggregate(total=Sum('total'))['total']
    ) or Decimal('0.00')

    trend_orders = orders
    trend_revenue = paid_positions if selected else paid_orders
    revenue_date = 'order__datetime' if selected else 'datetime'
    revenue_field = 'price' if selected else 'total'
    trend_orders = trend_orders.annotate(day=TruncDate('datetime', tzinfo=timezone))
    trend_revenue = trend_revenue.annotate(day=TruncDate(revenue_date, tzinfo=timezone))
    if cutoff:
        trend_orders = trend_orders.filter(day__gte=cutoff)
        trend_revenue = trend_revenue.filter(day__gte=cutoff)
    order_rows = list(trend_orders.values('day').annotate(value=Count('pk', distinct=True)).order_by('day'))
    revenue_rows = list(trend_revenue.values('day').annotate(value=Sum(revenue_field)).order_by('day'))
    mix = (
        active.annotate(day=TruncDate('order__datetime', tzinfo=timezone)).filter(day__gte=cutoff) if cutoff else active
    )
    product_rows = list(mix.values('product_id').annotate(count=Count('pk')).order_by('-count', 'product_id')[:5])
    products = event.products.in_bulk([row['product_id'] for row in product_rows])
    product_mix = [
        {'label': products[row['product_id']].name, 'value': row['count']}
        for row in product_rows
        if row['product_id'] in products
    ]
    product_mix_total = mix.count()
    other_count = product_mix_total - sum(row['value'] for row in product_mix)
    if other_count:
        product_mix.append({'label': _('Other'), 'value': other_count})
    return {
        **counts,
        'revenue': revenue,
        'pending': orders.filter(status=Order.STATUS_PENDING, require_approval=True).count(),
        'orders_trend': chart_series(order_rows, 'value', start=cutoff, end=now().astimezone(timezone).date()),
        'revenue_trend': chart_series(
            revenue_rows, 'value', event, start=cutoff, end=now().astimezone(timezone).date()
        ),
        'product_mix': chart_distribution(product_mix),
        'product_mix_total': product_mix_total,
    }


def talk_summary(event, user, admin, cutoff, timezone, can_list_speaker, can_view_schedule):
    submissions = event.submissions.all() if admin else submissions_for_user(event, user)
    by_state = {row['state']: row['total'] for row in submissions.values('state').annotate(total=Count('pk'))}
    confirmed = by_state.get(SubmissionStates.CONFIRMED, 0)
    accepted = by_state.get(SubmissionStates.ACCEPTED, 0)
    total = sum(by_state.values())
    scheduled = None
    if can_view_schedule:
        schedule = event.schedules.filter(version__isnull=True).first()
        scheduled = 0
        if schedule:
            scheduled = (
                schedule.talks.filter(
                    submission__in=submissions.filter(state__in=SubmissionStates.accepted_states),
                    is_visible=True,
                    start__isnull=False,
                    room__isnull=False,
                )
                .values('submission_id')
                .distinct()
                .count()
            )
    profiles = speaker_profiles_for_user(event, user, submissions=submissions) if can_list_speaker else None
    confirmed_speakers = (
        profiles.filter(user__submissions__in=submissions.filter(state=SubmissionStates.CONFIRMED)).distinct().count()
        if profiles is not None
        else None
    )
    incomplete = (
        profiles.filter(Q(biography__isnull=True) | Q(biography='') | Q(user__avatar__isnull=True) | Q(user__avatar=''))
        .distinct()
        .count()
        if profiles is not None
        else None
    )
    # This chart describes the current state of proposals submitted during the selected period.
    period = (
        submissions.annotate(day=TruncDate('created', tzinfo=timezone)).filter(day__gte=cutoff)
        if cutoff
        else submissions
    )
    distribution = [
        {'label': SubmissionStates.display_values[row['state']], 'value': row['total']}
        for row in period.values('state').annotate(total=Count('pk')).order_by('state')
    ]
    return {
        'proposals': total,
        'confirmed': confirmed,
        'accepted': accepted,
        'acceptance_rate': f'{(confirmed + accepted) / total:.0%}' if total else '0%',
        'speakers': confirmed_speakers,
        'incomplete': incomplete,
        'unscheduled': confirmed + accepted - scheduled if scheduled is not None else None,
        'distribution': chart_distribution(distribution),
        'distribution_total': sum(row['value'] for row in distribution),
    }


def plugin_summary(request, event, links):
    """Only read installed plugin data after its own navigation signal grants access."""
    cards, actions = [], []
    social = links.get('socialmedia')
    if social:
        posts = apps.get_model('socialmedia', 'SocialMediaPost').objects.filter(event=event)
        totals = posts.aggregate(
            scheduled=Count('pk', filter=Q(status='scheduled')),
            published=Count('pk', filter=Q(status='published')),
            failed=Count('pk', filter=Q(status='failed')),
        )
        cards.append(
            component(
                _('Social Media'),
                'share-alt',
                _('Needs attention') if totals['failed'] else _('Enabled'),
                social['url'],
                [
                    (_('Scheduled posts'), totals['scheduled']),
                    (_('Published posts'), totals['published']),
                    (_('Failed posts'), totals['failed']),
                ],
                'orange' if totals['failed'] else 'blue',
            )
        )
        log_url = next(
            (child['url'] for child in social.get('children', []) if child['url'].rstrip('/').endswith('/log')),
            social['url'],
        )
        if totals['failed']:
            actions.append(
                action(
                    _('Failed social posts'),
                    totals['failed'],
                    _('Review failed scheduled posts.'),
                    'share-alt',
                    log_url,
                    'danger',
                )
            )
    teamshifts = links.get('teamshifts')
    if teamshifts:
        # The plugin's dashboard allows role-restricted leads. Only show global
        # member/shift totals to full coordinators, not a restricted lead.
        teams = event.teams.filter(members=request.user).exclude(teamshifts_role='')
        full_access = (
            is_admin_mode_active(request)
            or teams.filter(teamshifts_role='coordinator').exists()
            or (
                not teams.exists()
                and request.user.has_event_permission(
                    event.organizer, event, 'can_change_event_settings', request=request
                )
            )
        )
        metrics = []
        if full_access:
            shifts = apps.get_model('teamshifts', 'Shift').objects.filter(event=event)
            members = apps.get_model('teamshifts', 'TeamMemberApplication').objects.filter(
                event=event, status='accepted'
            )
            metrics = [(_('Team members'), members.count()), (_('Scheduled shifts'), shifts.count())]
        cards.append(component(_('TeamShifts'), 'users', _('Enabled'), teamshifts['url'], metrics))
    exhibition = links.get('exhibition')
    if exhibition:
        metrics = []
        # Review-only users get the request review URL, never private exhibitor totals.
        if request.user.has_event_permission(
            event.organizer, event, ('can_change_event_settings', 'can_view_orders'), request=request
        ):
            info = apps.get_model('exhibition', 'ExhibitorInfo').objects.filter(event=event, active=True)
            totals = info.aggregate(
                exhibitors=Count('pk', filter=Q(is_exhibitor=True)),
                sponsors=Count('pk', filter=Q(is_sponsor=True)),
                booths=Count('booth_number', filter=Q(is_exhibitor=True) & ~Q(booth_number=''), distinct=True),
            )
            metrics = [
                (_('Exhibitors'), totals['exhibitors']),
                (_('Sponsors'), totals['sponsors']),
                (_('Booths'), totals['booths']),
            ]
        cards.append(component(_('Exhibitors & Sponsors'), 'building-o', _('Enabled'), exhibition['url'], metrics))
    return cards, actions


def restrict_dashboard_logs(request, queryset, permissions, access, plugin_modules):
    """Avoid revealing module or track information in the shared activity feed."""
    if not permissions['can_view_orders']:
        queryset = queryset.exclude(
            Q(
                content_type__model__in=(
                    'order',
                    'orderposition',
                    'orderpayment',
                    'orderrefund',
                    'checkin',
                    'checkinlist',
                    'cancellationrequest',
                    'waitinglistentry',
                )
            )
            | Q(action_type__contains='.order.')
            | Q(action_type__contains='.checkin.')
        )
    if not permissions['can_view_vouchers']:
        queryset = queryset.exclude(Q(content_type__model='voucher') | Q(action_type__contains='.voucher.'))
    with scope(event=request.event):
        if not access['has_talk_access'] or (
            not is_admin_mode_active(request) and get_allowed_tracks(request.event, request.user) is not None
        ):
            talk_actions = Q(
                content_type__model__in=(
                    'submission',
                    'speakerprofile',
                    'talkslot',
                    'review',
                    'schedule',
                    'cfp',
                    'submissiontype',
                    'track',
                    'reviewphase',
                )
            )
            for name in ('submission', 'speaker', 'talk', 'review', 'schedule', 'cfp'):
                talk_actions |= Q(action_type__contains=f'.{name}.')
            queryset = queryset.exclude(talk_actions)
    if not access['has_video_access']:
        queryset = queryset.exclude(
            Q(content_type__model__in=('room', 'streamschedule')) | Q(action_type__contains='.video.')
        )
    for module in KNOWN_COMPONENTS.difference(plugin_modules):
        queryset = queryset.exclude(Q(content_type__app_label=module) | Q(action_type__contains=f'.{module}.'))
    return queryset


def build_event_dashboard(request, subevent, permissions, access, timeline):
    """Build dashboard data without depending on hidden module or order data."""
    event = request.event
    user = request.user
    selected = subevent or event
    current = now()
    timezone = ZoneInfo(event.timezone)
    url_kwargs = {'organizer': event.organizer.slug, 'event': event.slug}
    period = request.GET.get('range', '30')
    if period not in dict(RANGES):
        period = '30'
    cutoff = current.astimezone(timezone).date() - timedelta(days=int(period) - 1) if period != 'all' else None

    def url(name, **query):
        path = reverse(name, kwargs=url_kwargs)
        return f'{path}?{urlencode(query)}' if query else path

    def ticket_url(name, **query):
        if subevent:
            query['subevent'] = subevent.pk
        return url(name, **query)

    def ticket_permission(name):
        return user.has_event_permission(event.organizer, event, name, request=request)

    admin = is_admin_mode_active(request)
    can_settings = permissions['can_change_event_settings']
    can_orders = permissions['can_view_orders']
    has_ticket = access['has_ticket_access']
    has_talk = access['has_talk_access']
    has_video = access['has_video_access']
    talk_created = (
        event.settings.create_for == EventCreatedFor.BOTH.value or event.settings.talk_schedule_public is not None
    )
    talk_available = has_talk and talk_created
    can_submissions = talk_available and (admin or user.has_perm('base.orga_list_submission', event))
    can_schedule = talk_available and (admin or user.has_perm('base.orga_view_schedule', event))
    can_speaker = talk_available and (admin or user.has_perm('base.orga_list_speakerprofile', event))
    can_edit_schedule = can_schedule and (admin or ticket_permission('can_change_submissions'))
    can_edit_talk = talk_available and (admin or user.has_perm('base.orga_update_submission', event))
    status, tone = event_status(event, selected, current)
    shop, shop_tone = shop_status(event, selected, current)
    settings_url = url('eventyay_common:event.live') if can_settings else None
    tickets_url = ticket_url('control:event.index') if has_ticket else None
    talks_url = url('orga:event.dashboard') if talk_available else None
    video_url = url('eventyay_common:event.create_access_to_video') if has_video else None
    orders_url = ticket_url('control:event.orders') if can_orders else None
    order_overview_url = ticket_url('control:event.orders.overview') if can_orders else None
    schedule_url = event.orga_urls.schedule if can_schedule else None
    cfp_url = event.orga_urls.cfp if talk_available and (admin or user.has_perm('base.update_event', event)) else None

    kpis = [metric(_('Event status'), status, 'flag', settings_url, tone)]
    cards, actions = [], []
    analytics = {}
    with scope(event=event):
        tickets = ticket_summary(event, subevent, cutoff, timezone) if can_orders else None
        if tickets is not None:
            kpis.extend(
                [
                    metric(_('Attendees ordered'), tickets['ordered'], 'users', orders_url),
                    metric(_('Attendees paid'), tickets['paid'], 'check-circle', order_overview_url, 'green'),
                    metric(_('Revenue'), currency(tickets['revenue'], event), 'money', order_overview_url, 'purple'),
                ]
            )
            analytics.update(
                {key: tickets[key] for key in ('orders_trend', 'revenue_trend', 'product_mix', 'product_mix_total')}
            )
            if permissions['can_change_orders']:
                order_qs = event.orders.all()
                if subevent:
                    order_qs = order_qs.filter(
                        all_positions__subevent=subevent, all_positions__canceled=False
                    ).distinct()
                overpaid = (
                    Order.annotate_overpayments(order_qs)
                    .filter(
                        (~Q(status=Order.STATUS_CANCELED) & Q(pending_sum_t__lt=0))
                        | (Q(status=Order.STATUS_CANCELED) & Q(pending_sum_rc__lt=0))
                    )
                    .count()
                )
                approved_pending = (
                    Order.annotate_overpayments(order_qs)
                    .filter(
                        status__in=(Order.STATUS_EXPIRED, Order.STATUS_PENDING),
                        pending_sum_t__lte=0,
                        require_approval=False,
                    )
                    .count()
                )
                pending_refunds = OrderRefund.objects.filter(
                    order__in=order_qs, state__in=(OrderRefund.REFUND_STATE_CREATED, OrderRefund.REFUND_STATE_EXTERNAL)
                ).count()
                cancellations = CancellationRequest.objects.filter(order__in=order_qs).count()
                for label, count, description, route, query, action_tone in (
                    (
                        _('Orders need approval'),
                        tickets['pending'],
                        _('Review pending approvals.'),
                        'control:event.orders',
                        {'status': 'pa'},
                        'warning',
                    ),
                    (
                        _('Overpaid orders'),
                        overpaid,
                        _('Review duplicate or excess payments.'),
                        'control:event.orders',
                        {'status': 'overpaid'},
                        'danger',
                    ),
                    (
                        _('Fully paid pending orders'),
                        approved_pending,
                        _('Review orders with payment received.'),
                        'control:event.orders',
                        {'status': 'pendingpaid'},
                        'warning',
                    ),
                    (
                        _('Refunds pending'),
                        pending_refunds,
                        _('Process outstanding refunds.'),
                        'control:event.orders.refunds',
                        {},
                        'warning',
                    ),
                    (
                        _('Cancellation requests'),
                        cancellations,
                        _('Review requested cancellations.'),
                        'control:event.orders',
                        {'status': 'rc'},
                        'warning',
                    ),
                ):
                    if count:
                        actions.append(
                            action(label, count, description, 'ticket', ticket_url(route, **query), action_tone)
                        )
        if has_ticket:
            ticket_metrics = []
            if tickets is not None:
                ticket_metrics = [
                    (_('Attendees ordered'), tickets['ordered']),
                    (_('Attendees paid'), tickets['paid']),
                    (_('Awaiting approval'), tickets['pending']),
                    (_('Revenue'), currency(tickets['revenue'], event)),
                ]
            cards.append(component(_('Tickets'), 'ticket', shop, tickets_url, ticket_metrics, shop_tone))
        if can_settings and has_ticket and not event.products.exists():
            actions.append(
                action(
                    _('Ticketing setup'),
                    1,
                    _('Create ticket products to start selling tickets.'),
                    'cog',
                    url('control:event.quick'),
                    'info',
                )
            )
        if can_orders:
            lists = event.checkin_lists.filter(subevent=subevent) if subevent else event.checkin_lists.all()
            list_count = lists.count()
            cards.append(
                component(
                    _('Check-in'),
                    'check-square-o',
                    _('Ready') if list_count else _('Not configured'),
                    ticket_url('control:event.orders.checkinlists'),
                    [(_('Check-in lists'), list_count)],
                    'green' if list_count else 'muted',
                )
            )
        badges_active = (
            'eventyay.plugins.badges' in event.get_plugins()
            and 'eventyay.plugins.badges' not in GlobalPluginConfig.get_disabled_modules()
        )
        if badges_active and (can_settings or can_orders):
            badge_count = event.badge_layouts.count()
            cards.append(
                component(
                    _('Badges'),
                    'id-card-o',
                    _('Ready') if badge_count else _('Not configured'),
                    url('plugins:badges:index'),
                    [(_('Badge layouts'), badge_count)],
                    'green' if badge_count else 'muted',
                )
            )

        talks = (
            talk_summary(event, user, admin, cutoff, timezone, can_speaker, can_schedule) if can_submissions else None
        )
        if has_talk:
            talk_metrics = []
            if talks is not None:
                kpis.append(
                    metric(
                        _('Confirmed sessions'),
                        talks['confirmed'],
                        'calendar-check-o',
                        event.orga_urls.submissions + '?state=confirmed',
                        'green',
                    )
                )
                if talks['speakers'] is not None:
                    kpis.append(
                        metric(
                            _('Confirmed speakers'),
                            talks['speakers'],
                            'users',
                            event.orga_urls.speakers + '?readiness=confirmed',
                            'blue',
                        )
                    )
                talk_metrics = [
                    (_('Confirmed sessions'), talks['confirmed']),
                    (_('Proposals'), talks['proposals']),
                    (_('Acceptance rate'), talks['acceptance_rate']),
                ]
                if talks['speakers'] is not None:
                    talk_metrics.append((_('Confirmed speakers'), talks['speakers']))
                analytics.update({key: talks[key] for key in ('distribution', 'distribution_total')})
                if can_edit_talk and talks['accepted']:
                    actions.append(
                        action(
                            _('Sessions awaiting confirmation'),
                            talks['accepted'],
                            _('Follow up with accepted speakers.'),
                            'calendar',
                            event.orga_urls.submissions + '?state=accepted',
                            'danger',
                        )
                    )
                if can_edit_schedule and talks['unscheduled']:
                    actions.append(
                        action(
                            _('Accepted sessions not scheduled'),
                            talks['unscheduled'],
                            _('Assign sessions to schedule slots.'),
                            'calendar-times-o',
                            schedule_url,
                        )
                    )
                if can_speaker and can_edit_talk and talks['incomplete']:
                    actions.append(
                        action(
                            _('Incomplete speaker profiles'),
                            talks['incomplete'],
                            _('Review speaker details.'),
                            'user',
                            event.orga_urls.speakers,
                            'caution',
                        )
                    )
            cards.append(
                component(
                    _('Talks & Speakers'),
                    'comments',
                    event.talk_component_presale_status['text'] if talk_available else _('Not configured'),
                    talks_url or settings_url,
                    talk_metrics,
                    'green' if talk_available and event.talks_published else 'muted',
                )
            )
        if has_video:
            configured = is_video_enabled(event)
            video_metrics = []
            if ticket_permission('can_video_manage_content'):
                rooms = event.rooms.filter(deleted=False)
                video_metrics = [
                    (_('Rooms'), rooms.count()),
                    (
                        _('Stream schedules'),
                        apps.get_model('base', 'StreamSchedule')
                        .objects.filter(room__event=event, room__deleted=False)
                        .count(),
                    ),
                ]
            cards.append(
                component(
                    _('Video'),
                    'video-camera',
                    _('Configured') if configured else _('Not configured'),
                    video_url,
                    video_metrics,
                    'green' if configured else 'muted',
                )
            )
            if not configured and can_settings:
                actions.append(
                    action(_('Video setup'), 1, _('Complete video configuration.'), 'video-camera', video_url, 'info')
                )

        plugin_links = {}
        for receiver, items in nav_event_common.send(event, request=request):
            name = receiver.__module__.split('.')[0]
            if name in KNOWN_COMPONENTS and items:
                plugin_links[name] = items[0]
        plugin_cards, plugin_actions = plugin_summary(request, event, plugin_links)
        cards.extend(plugin_cards)
        actions.extend(plugin_actions)
        if can_settings:
            globally_disabled = GlobalPluginConfig.get_disabled_modules()
            for plugin_name, label, icon in (
                ('socialmedia', _('Social Media'), 'share-alt'),
                ('teamshifts', _('TeamShifts'), 'users'),
                ('exhibition', _('Exhibitors & Sponsors'), 'building-o'),
            ):
                if (
                    plugin_name not in plugin_links
                    and apps.is_installed(plugin_name)
                    and (plugin_name not in event.get_plugins() or plugin_name in globally_disabled)
                ):
                    cards.append(
                        component(label, icon, _('Disabled'), url('eventyay_common:event.plugins'), tone='muted')
                    )
        # Retain other installed plugins' existing extension output, but avoid
        # duplicating built-in module summaries or bypassing their permission gates.
        extra_components = [
            content
            for receiver, content in event_dashboard_components.send(event, request=request)
            if receiver.__module__.split('.')[0] not in KNOWN_COMPONENTS and content
        ]

        can_manage_teams = all(
            user.has_organizer_permission(event.organizer, permission, request=request)
            for permission in (
                'can_change_organizer_settings',
                'can_change_teams',
            )
        )
        visible_teams = event.teams.all() if can_manage_teams else event.teams.filter(members=user)
        visible_teams = visible_teams.order_by('name')
        if can_manage_teams:
            team_rows = list(
                visible_teams.annotate(member_count=Count('members', distinct=True)).values(
                    'name', 'all_events', 'member_count'
                )[:7]
            )
        else:
            team_rows = list(visible_teams.values('name', 'all_events')[:7])
        teams = [row['name'] for row in team_rows]

        milestones = [
            {
                'date': item['time'],
                'label': item['entry'].description,
                'url': item['entry'].edit_url if can_settings else None,
            }
            for item in timeline
            if has_ticket
        ]
        if not milestones:
            milestones = [{'date': selected.date_from, 'label': _('Event starts'), 'url': settings_url}]
            if selected.date_to:
                milestones.append({'date': selected.date_to, 'label': _('Event ends'), 'url': settings_url})
        if talk_available:
            if hasattr(event, 'cfp') and event.cfp.max_deadline:
                milestones.append(
                    {'date': event.cfp.max_deadline, 'label': _('Call for Proposals closes'), 'url': cfp_url}
                )
            if can_submissions:
                for deadline in event.review_phases.filter(end__isnull=False).values_list('end', flat=True):
                    milestones.append(
                        {'date': deadline, 'label': _('Review phase ends'), 'url': event.orga_urls.reviews}
                    )
        cfp_open = bool(talk_available and hasattr(event, 'cfp') and event.cfp.is_open)
        schedule_released = bool(can_schedule and event.current_schedule)
        milestones.sort(key=lambda item: item['date'])
        past = [item for item in milestones if item['date'] < current]
        future = [item for item in milestones if item['date'] >= current]
        milestones = past[-2:] + future[:6] if future else past[-6:]
        for item in milestones:
            item['past'] = item['date'] < current
            item['date'] = item['date'].astimezone(timezone)

    is_past = (selected.date_to or selected.date_from) < current
    started = selected.date_from <= current
    workflow = [
        workflow_step(_('Setup'), 'cog', 'done' if event.live else 'current', settings_url),
        workflow_step(
            _('Ticketing'),
            'ticket',
            'todo'
            if not has_ticket
            else (
                'done'
                if selected.presale_has_ended
                else 'current'
                if selected.presale_is_running and event.tickets_published
                else 'todo'
            ),
            tickets_url,
            shop if has_ticket else _('Unavailable'),
        ),
        workflow_step(
            _('Call for Proposals'),
            'bullhorn',
            'todo' if not talk_available else ('current' if cfp_open else 'done'),
            cfp_url or talks_url,
            _('Unavailable') if not talk_available else None,
        ),
        workflow_step(
            _('Schedule'),
            'calendar',
            'done' if schedule_released else 'current' if can_schedule and talks and talks['proposals'] else 'todo',
            schedule_url,
            _('Unavailable') if not can_schedule else None,
        ),
        workflow_step(_('Live Event'), 'play-circle', 'done' if is_past else 'current' if started else 'todo'),
        workflow_step(_('Wrap-up'), 'flag-checkered', 'current' if is_past else 'todo'),
    ]
    analytics_filters = [('all', _('All'))]
    if order_overview_url:
        analytics_filters.extend([('orders', _('Orders')), ('revenue', _('Revenue')), ('products', _('Products'))])
    if talks_url and analytics.get('distribution_total') is not None:
        analytics_filters.append(('proposals', _('Proposals')))
    analytics_filter = request.GET.get('metric', 'all')
    if analytics_filter not in dict(analytics_filters):
        analytics_filter = 'all'

    return {
        'status': status,
        'status_tone': tone,
        'shop': shop,
        'shop_tone': shop_tone,
        'public_url': build_absolute_uri(event, 'presale:event.index'),
        'workflow': workflow,
        'actions': actions,
        'kpis': kpis,
        'components': cards,
        'extra_components': extra_components,
        'milestones': milestones,
        'teams': teams[:6],
        'team_rows': team_rows[:6],
        'show_team_members': can_manage_teams,
        'more_teams': max(0, visible_teams.count() - 6) if len(teams) > 6 else 0,
        'teams_url': reverse('eventyay_common:organizer.teams', kwargs={'organizer': event.organizer.slug})
        + '?section=permissions'
        if can_manage_teams
        else None,
        'schedule_url': schedule_url,
        'settings_url': settings_url,
        'analytics': analytics,
        'ranges': RANGES,
        'analytics_filters': analytics_filters,
        'analytics_filter': analytics_filter,
        'period': period,
        'orders_url': order_overview_url,
        'talk_analytics_url': talks_url,
        'logs_url': url('control:event.log') if has_ticket else None,
        'plugin_modules': tuple(plugin_links),
    }
