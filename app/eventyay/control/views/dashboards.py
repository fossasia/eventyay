from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import datetime

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db.models import (
    Count,
    Exists,
    IntegerField,
    Max,
    Min,
    OuterRef,
    Prefetch,
    Q,
    Subquery,
    Sum,
)
from django.db.models.functions import Coalesce, Greatest
from django.dispatch import receiver
from django.http import JsonResponse
from django.shortcuts import render
from django.template.loader import get_template
from django.urls import reverse
from django.utils import formats
from django.utils.formats import date_format
from django.utils.html import escape
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext, pgettext
from django_scopes import scope

from eventyay.base.decimal import round_decimal
from eventyay.base.meetup import is_meetup_event
from eventyay.base.models import (
    Product,
    ProductCategory,
    ProductVariation,
    Order,
    OrderPosition,
    OrderRefund,
    Question,
    Quota,
    RequiredAction,
    SubEvent,
    Voucher,
    WaitingListEntry,
)
from eventyay.base.services.quotas import QuotaAvailability
from eventyay.base.settings import is_event_series_creation_enabled, is_meetup_creation_enabled
from eventyay.base.timeline import timeline_for_event
from eventyay.control.forms.event import CommentForm
from eventyay.control.signals import (
    event_dashboard_widgets,
    user_dashboard_widgets,
)
from eventyay.plugins.statistics.views import get_statistics_context
from eventyay.helpers.daterange import daterange

from ...base.models.orders import CancellationRequest
from ..logdisplay import OVERVIEW_BANLIST

NUM_WIDGET = '<div class="numwidget"><span class="num">{num}</span><span class="text">{text}</span></div>'


@receiver(signal=event_dashboard_widgets)
def base_widgets(sender, subevent=None, lazy=False, **kwargs):
    if not lazy:
        prodc = (
            Product.objects.filter(
                event=sender,
                active=True,
            )
            .filter(
                (Q(available_until__isnull=True) | Q(available_until__gte=now()))
                & (Q(available_from__isnull=True) | Q(available_from__lte=now()))
            )
            .count()
        )

        if subevent:
            opqs = OrderPosition.objects.filter(subevent=subevent)
        else:
            opqs = OrderPosition.objects

        tickc = opqs.filter(
            order__event=sender,
            product__admission=True,
            order__status__in=(Order.STATUS_PAID, Order.STATUS_PENDING),
        ).count()

        paidc = opqs.filter(
            order__event=sender,
            product__admission=True,
            order__status=Order.STATUS_PAID,
        ).count()

        if subevent:
            rev = opqs.filter(order__event=sender, order__status=Order.STATUS_PAID).aggregate(sum=Sum('price'))[
                'sum'
            ] or Decimal('0.00')
        else:
            rev = Order.objects.filter(event=sender, status=Order.STATUS_PAID).aggregate(sum=Sum('total'))[
                'sum'
            ] or Decimal('0.00')

    return [
        {
            'content': None if lazy else NUM_WIDGET.format(num=tickc, text=_('Attendees (ordered)')),
            'lazy': 'attendees-ordered',
            'display_size': 'small',
            'priority': 100,
            'url': reverse(
                'control:event.orders',
                kwargs={'event': sender.slug, 'organizer': sender.organizer.slug},
            )
            + ('?subevent={}'.format(subevent.pk) if subevent else ''),
        },
        {
            'content': None if lazy else NUM_WIDGET.format(num=paidc, text=_('Attendees (paid)')),
            'lazy': 'attendees-paid',
            'display_size': 'small',
            'priority': 100,
            'url': reverse(
                'control:event.orders.overview',
                kwargs={'event': sender.slug, 'organizer': sender.organizer.slug},
            )
            + ('?subevent={}'.format(subevent.pk) if subevent else ''),
        },
        {
            'content': None
            if lazy
            else NUM_WIDGET.format(
                num=formats.localize(round_decimal(rev, sender.currency)),
                text=_('Total revenue ({currency})').format(currency=sender.currency),
            ),
            'lazy': 'total-revenue',
            'display_size': 'small',
            'priority': 100,
            'url': reverse(
                'control:event.orders.overview',
                kwargs={'event': sender.slug, 'organizer': sender.organizer.slug},
            )
            + ('?subevent={}'.format(subevent.pk) if subevent else ''),
        },
        {
            'content': None if lazy else NUM_WIDGET.format(num=prodc, text=_('Active products')),
            'lazy': 'active-products',
            'display_size': 'small',
            'priority': 100,
            'url': reverse(
                'control:event.products',
                kwargs={'event': sender.slug, 'organizer': sender.organizer.slug},
            ),
        },
    ]


@receiver(signal=event_dashboard_widgets)
def waitinglist_widgets(sender, subevent=None, lazy=False, **kwargs):
    widgets = []

    wles = WaitingListEntry.objects.filter(event=sender, subevent=subevent, voucher__isnull=True)
    if wles.exists():
        if not lazy:
            quota_cache = {}
            happy = 0
            tuples = wles.values('product', 'variation').order_by().annotate(cnt=Count('id'))

            products = {
                i.pk: i
                for i in sender.products.filter(id__in=[t['product'] for t in tuples]).prefetch_related(
                    Prefetch(
                        'quotas',
                        to_attr='_subevent_quotas',
                        queryset=sender.quotas.using(settings.DATABASE_REPLICA).filter(subevent=subevent),
                    ),
                )
            }
            vars = {
                i.pk: i
                for i in ProductVariation.objects.filter(
                    product__event=sender,
                    id__in=[t['variation'] for t in tuples if t['variation']],
                ).prefetch_related(
                    Prefetch(
                        'quotas',
                        to_attr='_subevent_quotas',
                        queryset=sender.quotas.using(settings.DATABASE_REPLICA).filter(subevent=subevent),
                    ),
                )
            }

            for wlt in tuples:
                product = products.get(wlt['product'])
                variation = vars.get(wlt['variation'])
                if not product:
                    continue
                quotas = (
                    variation._get_quotas(subevent=subevent) if variation else product._get_quotas(subevent=subevent)
                )
                row = (
                    variation.check_quotas(subevent=subevent, count_waitinglist=False, _cache=quota_cache)
                    if variation
                    else product.check_quotas(subevent=subevent, count_waitinglist=False, _cache=quota_cache)
                )
                if row[1] is None:
                    happy += 1
                elif row[1] > 0:
                    happy += 1
                    for q in quotas:
                        if q.size is not None:
                            quota_cache[q.pk] = (
                                quota_cache[q.pk][0],
                                quota_cache[q.pk][1] - 1,
                            )

        widgets.append(
            {
                'content': None
                if lazy
                else NUM_WIDGET.format(
                    num=str(happy),
                    text=_('available to give to people on waiting list'),
                ),
                'lazy': 'waitinglist-avail',
                'priority': 50,
                'url': reverse(
                    'control:event.orders.waitinglist',
                    kwargs={
                        'event': sender.slug,
                        'organizer': sender.organizer.slug,
                    },
                ),
            }
        )
        widgets.append(
            {
                'content': None
                if lazy
                else NUM_WIDGET.format(num=str(wles.count()), text=_('total waiting list length')),
                'lazy': 'waitinglist-length',
                'display_size': 'small',
                'priority': 50,
                'url': reverse(
                    'control:event.orders.waitinglist',
                    kwargs={
                        'event': sender.slug,
                        'organizer': sender.organizer.slug,
                    },
                ),
            }
        )

    return widgets


@receiver(signal=event_dashboard_widgets)
def quota_widgets(sender, subevent=None, lazy=False, **kwargs):
    widgets = []
    quotas = sender.quotas.filter(subevent=subevent)

    qa = QuotaAvailability()
    if quotas:
        qa.queue(*quotas)
        qa.compute(allow_cache=True)

    for q in quotas:
        if not lazy:
            status, left = qa.results[q] if q in qa.results else q.availability(allow_cache=True)
        widgets.append(
            {
                'content': None
                if lazy
                else NUM_WIDGET.format(
                    num='{}/{}'.format(left, q.size) if q.size is not None else '\u221e',
                    text=_('{quota} left').format(quota=escape(q.name)),
                ),
                'lazy': 'quota-{}'.format(q.pk),
                'display_size': 'small',
                'priority': 50,
                'url': reverse(
                    'control:event.products.quotas.show',
                    kwargs={
                        'event': sender.slug,
                        'organizer': sender.organizer.slug,
                        'quota': q.id,
                    },
                ),
            }
        )
    return widgets


@receiver(signal=event_dashboard_widgets)
def shop_state_widget(sender, **kwargs):
    request = kwargs.get('request')
    is_common = bool(request and request.path.startswith('/common/'))
    if is_meetup_event(sender):
        label = _('Meetup is') if is_common else _('Registration is')
    else:
        label = _('Event is') if is_common else _('Ticket shop is')
    url_name = 'eventyay_common:event.live' if is_common else 'control:event.live'
    if is_common:
        state = (
            _('live (private test mode)')
            if sender.live and sender.private_testmode
            else (
                _('live and in test mode')
                if sender.live and sender.testmode
                else (
                    _('live')
                    if sender.live
                    else (
                        _('in private test mode')
                        if sender.private_testmode
                        else (_('in test mode') if sender.testmode else _('not yet public'))
                    )
                )
            )
        )
        icon = (
            'fa-check-circle'
            if sender.live and not sender.testmode and not sender.private_testmode
            else ('fa-warning' if sender.live else 'fa-times-circle')
        )
        css_class = 'live' if sender.live else 'off'
    else:
        ticket_status = sender.ticket_component_presale_status
        state = ticket_status['text']
        icon = ticket_status['icon']
        css_class = ticket_status['class']
    return [
        {
            'key': 'shop_state',
            'display_size': 'small',
            'priority': 1000,
            'content': (
                '<div class="shopstate">{t1}<br>'
                '<span class="{cls}"><span class="fa {icon}"></span> {state}</span>'
                '{t2}</div>'
            ).format(
                t1=label,
                t2=_('Click here to change'),
                state=state,
                icon=icon,
                cls=css_class,
            ),
            'url': reverse(
                url_name,
                kwargs={'event': sender.slug, 'organizer': sender.organizer.slug},
            ),
        }
    ]


@receiver(signal=event_dashboard_widgets)
def checkin_widget(sender, subevent=None, lazy=False, **kwargs):
    widgets = []
    qs = sender.checkin_lists.filter(subevent=subevent)
    for cl in qs:
        widgets.append(
            {
                'content': None
                if lazy
                else NUM_WIDGET.format(
                    num='{}/{}'.format(cl.inside_count, cl.position_count),
                    text=_('Present – {list}').format(list=escape(cl.name)),
                ),
                'lazy': 'checkin-{}'.format(cl.pk),
                'display_size': 'small',
                'priority': 50,
                'url': reverse(
                    'control:event.orders.checkinlists.show',
                    kwargs={
                        'event': sender.slug,
                        'organizer': sender.organizer.slug,
                        'list': cl.pk,
                    },
                ),
            }
        )
    return widgets


@receiver(signal=event_dashboard_widgets)
def welcome_wizard_widget(sender, **kwargs):
    request = kwargs.get('request')
    if request is None or not request.user.has_event_permission(
        sender.organizer, sender, 'can_change_event_settings', request=request
    ):
        return []

    template = get_template('pretixcontrol/event/dashboard_widget_welcome.html')
    ctx = {'title': _('Tickets')}
    kwargs = {'event': sender.slug, 'organizer': sender.organizer.slug}

    if not sender.products.exists():
        ctx.update(
            {
                'subtitle': _('Get started with ticketing'),
                'text': _(
                    'To start selling tickets, you need to create products or quotas. The fastest way to create '
                    'this is to use our setup tool.'
                ),
                'button_text': _('Set up Ticketing'),
                'button_url': reverse('control:event.quick', kwargs=kwargs),
            }
        )
    else:
        return []
    return [{'display_size': 'full', 'priority': 2000, 'content': template.render(ctx)}]


def get_dashboard_kpi_context(request, subevent, can_view_orders, can_change_event_settings):
    """Build the "At a glance" KPI data for the tickets dashboard.

    Reuses the same calculations as the dashboard widget receivers so the KPI
    cards stay consistent with the existing numbers:

    * ordered / paid attendees -> admission ``OrderPosition`` counts by order
      status (see :func:`base_widgets`).
    * total revenue -> paid ``Order.total`` (or ``OrderPosition.price`` for a
      single subevent), matching :func:`base_widgets`.
    * waiting list -> ``WaitingListEntry`` count (see
      :func:`waitinglist_widgets`).
    * checked in -> distinct order positions across the relevant check-in
      lists, so a position on several lists is only counted once.
    * ticket shop status -> :attr:`Event.ticket_component_presale_status`.

    When no ``subevent`` is selected on an event series, counts span all dates
    (the subevent filter is applied only when a date is chosen). ``checked_in``
    and ``checkin_total`` are computed over distinct positions with live
    queries (not the 60s-cached per-list properties) to avoid double counting
    and stale denominators.

    Returns ``None`` when the user may not view orders, so the template can skip
    the whole section.
    """
    event = request.event
    if not can_view_orders:
        return None

    with scope(event=event):
        # canceled=False is spelled out even though OrderPosition.objects already
        # excludes canceled positions, so the intent is clear: a single canceled
        # ticket in a still-paid order must not count as an attendee or revenue.
        admission_qs = OrderPosition.objects.filter(
            order__event=event, product__admission=True, canceled=False
        )
        if subevent:
            admission_qs = admission_qs.filter(subevent=subevent)

        ordered_attendees = admission_qs.filter(
            order__status__in=(Order.STATUS_PAID, Order.STATUS_PENDING),
        ).count()
        paid_attendees = admission_qs.filter(order__status=Order.STATUS_PAID).count()

        if subevent:
            total_revenue = OrderPosition.objects.filter(
                order__event=event, subevent=subevent, order__status=Order.STATUS_PAID, canceled=False
            ).aggregate(sum=Sum('price'))['sum'] or Decimal('0.00')
        else:
            total_revenue = Order.objects.filter(event=event, status=Order.STATUS_PAID).aggregate(
                sum=Sum('total')
            )['sum'] or Decimal('0.00')

        waiting_qs = WaitingListEntry.objects.filter(event=event, voucher__isnull=True)
        if subevent:
            waiting_qs = waiting_qs.filter(subevent=subevent)
        waiting_list = waiting_qs.count()

        # Check-in totals over DISTINCT positions across the relevant lists.
        # Each list restricts to its own subevent/products, so iterating all of
        # the event's lists (when no date is selected) still covers every date.
        # When a date IS selected, include event-level lists (subevent=None)
        # too -- they apply to every date, matching the API/device behaviour --
        # but scope their positions to the selected date.
        checkin_lists = event.checkin_lists.all()
        if subevent:
            checkin_lists = checkin_lists.filter(Q(subevent=subevent) | Q(subevent__isnull=True))

        position_ids = set()
        inside_ids = set()
        has_checkin_lists = False
        for cl in checkin_lists:
            has_checkin_lists = True
            positions = cl.positions
            positions_inside = cl.positions_inside
            if subevent and cl.subevent_id is None:
                positions = positions.filter(subevent=subevent)
                positions_inside = positions_inside.filter(subevent=subevent)
            position_ids.update(positions.values_list('pk', flat=True))
            inside_ids.update(positions_inside.values_list('pk', flat=True))
        checkin_total = len(position_ids)
        checked_in = len(inside_ids)

    return {
        'ticket_shop_status': event.ticket_component_presale_status,
        'ordered_attendees': ordered_attendees,
        'paid_attendees': paid_attendees,
        'total_revenue': total_revenue,
        'total_revenue_display': formats.localize(round_decimal(total_revenue, event.currency)),
        'currency': event.currency,
        'waiting_list': waiting_list,
        'checked_in': checked_in,
        'checkin_total': checkin_total,
        'has_checkin_lists': has_checkin_lists,
        'can_change_event_settings': can_change_event_settings,
        # Querystring suffix so KPI links stay scoped to the selected date.
        'subevent_qs': f'?subevent={subevent.pk}' if subevent else '',
        # Waiting-list card counts entries without a voucher (status=w), so its
        # link must carry that filter too (and the selected date, if any).
        'waitinglist_qs': (f'?subevent={subevent.pk}&status=w' if subevent else '?status=w'),
    }


def get_dashboard_sales_context(request, subevent, can_view_orders, can_change_items):
    """Build the "Sales and capacity" table data for the tickets dashboard.

    One row per quota (quotas carry the capacity and availability), showing the
    quota's products, ordered/paid/pending counts, remaining availability,
    capacity and a status. Each row's numbers come from a single
    ``QuotaAvailability`` computation (``full_results=True``) so we reuse the
    canonical quota maths instead of recomputing it. ``full_results`` cannot be
    combined with ``allow_cache``, so this computes fresh.

    The totals row is a separate ``OrderPosition`` count over the positions the
    rows cover, each counted once even when it falls in several quotas.
    Capacity and remaining have no total, since overlapping quotas cannot be
    added up.

    Status maps the ``Quota.AVAILABILITY_*`` result (and ``closed``) the same way
    as ``pretixcontrol/items/fragment_quota_availability.html``:

    * closed -> disabled (grey)
    * AVAILABILITY_OK -> on sale (green)
    * AVAILABILITY_RESERVED -> limited (orange)
    * AVAILABILITY_ORDERED -> sold out, pending orders (orange)
    * AVAILABILITY_GONE -> sold out (red)

    Quota detail links are only set when the user may change items, which the
    quota detail view requires; otherwise the template renders plain text.

    Returns ``None`` when the user may not view orders (so the template skips the
    section) and sets ``has_quotas`` False for a meaningful empty state.
    """
    event = request.event
    if not can_view_orders:
        return None

    def orders_url(product_id, status, subevent_id=None):
        """Order list URL filtered to one product, status and (optional) date."""
        url = reverse(
            'control:event.orders',
            kwargs={'organizer': event.organizer.slug, 'event': event.slug},
        )
        params = []
        if subevent_id is not None:
            params.append(f'subevent={subevent_id}')
        params.append(f'product={product_id}')
        params.append(f'status={status}')
        return url + '?' + '&'.join(params)

    with scope(event=event):
        # Quotas are per-date; only filter by the selected date when one is
        # chosen. Event-level quotas (subevent=None) apply to every date, so
        # include them alongside the selected date's quotas (matching how
        # QuotaAvailability and the check-in lists treat subevent=None).
        quotas_qs = event.quotas.all()
        if subevent:
            quotas_qs = quotas_qs.filter(Q(subevent=subevent) | Q(subevent__isnull=True))
        # Annotate variation counts so we never query has_variations per product.
        quotas = list(
            quotas_qs.prefetch_related(
                Prefetch(
                    'products',
                    queryset=Product.objects.annotate(variation_count=Count('variations')),
                ),
                Prefetch('variations', queryset=ProductVariation.objects.select_related('product')),
            )
        )
        for q in quotas:
            q.prefetched_products = list(q.products.all())
            q.prefetched_variations = list(q.variations.all())

        qa = QuotaAvailability(full_results=True)
        if quotas:
            qa.queue(*quotas)
            qa.compute()

        rows = []
        # Totals cover exactly the positions the rows count, each once. A
        # position belongs to a quota when its date matches the quota's date
        # (no date for an event-level quota) and its product or variation is
        # in the quota -- the same rule QuotaAvailability._compute_orders uses.
        # Building the filter per quota keeps each quota's date scope, so a
        # product sold on a date without a matching quota is not counted.
        # Summing the rows instead would double-count products in several
        # quotas.
        totals_scope = Q()

        for q in quotas:
            paid = qa.count_paid_orders.get(q, 0)
            pending = qa.count_pending_orders.get(q, 0)
            ordered = paid + pending
            status_code, left = qa.results.get(q, (Quota.AVAILABILITY_OK, None))

            if q.closed:
                status_key, status_label, status_dot = 'disabled', _('Disabled'), 'td-dot-neutral'
            elif status_code == Quota.AVAILABILITY_OK:
                status_key, status_label, status_dot = 'on_sale', _('On sale'), 'td-dot-success'
            elif status_code == Quota.AVAILABILITY_RESERVED:
                status_key, status_label, status_dot = 'limited', _('Limited'), 'td-dot-warning'
            elif status_code == Quota.AVAILABILITY_ORDERED:
                status_key, status_label, status_dot = 'pending', _('Sold out (pending orders)'), 'td-dot-warning'
            else:  # AVAILABILITY_GONE
                status_key, status_label, status_dot = 'sold_out', _('Sold out'), 'td-dot-danger'

            # Single-product quotas can link counts to the filtered order list;
            # otherwise point at the quota detail, which breaks down its orders.
            # The quota detail view requires can_change_items, so without it
            # there is no link (the template then shows plain text).
            quota_url = (
                reverse(
                    'control:event.products.quotas.show',
                    kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'quota': q.pk},
                )
                if can_change_items
                else None
            )
            single_product = (
                q.prefetched_products[0]
                if len(q.prefetched_products) == 1 and not q.prefetched_variations
                else None
            )
            # An event-level quota in a series (subevent=None) counts only
            # positions without a date, which the order list cannot filter
            # for, so its counts would not match -- use the quota detail.
            event_level_in_series = event.has_subevents and q.subevent_id is None
            if single_product is not None and not event_level_in_series:
                # Scope to the quota's own date so the list matches the row,
                # even when no dashboard date is selected. "Ordered" is paid
                # or pending, the order list's 'np' filter.
                pid, sid = single_product.pk, q.subevent_id
                ordered_url = orders_url(pid, 'np', sid)
                paid_url = orders_url(pid, 'p', sid)
                pending_url = orders_url(pid, 'n', sid)
            else:
                ordered_url = paid_url = pending_url = quota_url

            # List a product by name unless this quota links specific
            # variations of it, in which case list those variations instead.
            products_with_linked_vars = {v.product_id for v in q.prefetched_variations}
            product_names = [
                str(p) for p in q.prefetched_products if not p.variation_count or p.pk not in products_with_linked_vars
            ]
            product_names += [f'{v.product} – {v}' for v in q.prefetched_variations]

            rows.append(
                {
                    'name': q.name,
                    'products': product_names,
                    'ordered': ordered,
                    'paid': paid,
                    'pending': pending,
                    'remaining': left,  # None means unlimited
                    'capacity': q.size,  # None means unlimited
                    'status_key': status_key,
                    'status_label': status_label,
                    'status_dot': status_dot,
                    'quota_url': quota_url,
                    'ordered_url': ordered_url,
                    'paid_url': paid_url,
                    'pending_url': pending_url,
                }
            )

            product_ids = [p.pk for p in q.prefetched_products]
            variation_ids = [v.pk for v in q.prefetched_variations]
            if product_ids or variation_ids:
                items = Q(variation_id__isnull=True, product_id__in=product_ids) | Q(variation_id__in=variation_ids)
                date = Q(subevent_id=q.subevent_id) if q.subevent_id else Q(subevent__isnull=True)
                totals_scope |= date & items

        # Capacity and remaining are intentionally omitted ('n/a'): they cannot
        # be summed across overlapping quotas without overstating the event.
        total_paid = total_pending = 0
        if totals_scope:
            # canceled=False is explicit (OrderPosition.objects already excludes
            # them) so a canceled ticket in a paid order is never counted.
            totals = (
                OrderPosition.objects.filter(order__event=event, canceled=False)
                .filter(totals_scope)
                .aggregate(
                    paid=Count('pk', filter=Q(order__status=Order.STATUS_PAID)),
                    pending=Count('pk', filter=Q(order__status=Order.STATUS_PENDING)),
                )
            )
            total_paid, total_pending = totals['paid'], totals['pending']

    return {
        'rows': rows,
        'has_quotas': bool(rows),
        'totals': {
            'ordered': total_paid + total_pending,
            'paid': total_paid,
            'pending': total_pending,
            # Not summable across overlapping quotas.
            'remaining': 'n/a',
            'capacity': 'n/a',
        },
    }


def event_index(request, organizer, event):
    """Tickets dashboard for one event, optionally scoped to a selected date."""
    subevent = None
    if request.GET.get('subevent', '') != '' and request.event.has_subevents:
        i = request.GET.get('subevent', '')
        try:
            subevent = request.event.subevents.get(pk=i)
        except SubEvent.DoesNotExist:
            pass

    can_view_orders = request.user.has_event_permission(
        request.organizer, request.event, 'can_view_orders', request=request
    )
    can_change_orders = request.user.has_event_permission(
        request.organizer, request.event, 'can_change_orders', request=request
    )
    can_change_event_settings = request.user.has_event_permission(
        request.organizer, request.event, 'can_change_event_settings', request=request
    )
    can_view_vouchers = request.user.has_event_permission(
        request.organizer, request.event, 'can_view_vouchers', request=request
    )
    widgets = []
    if can_view_orders:
        for r, result in event_dashboard_widgets.send(
            sender=request.event,
            subevent=subevent,
            lazy=True,
            request=request,
        ):
            widgets.extend(result)

    qs = (
        request.event.logentry_set.all()
        .select_related('user', 'content_type', 'api_token', 'oauth_application', 'device')
        .order_by('-datetime')
    )
    qs = qs.exclude(action_type__in=OVERVIEW_BANLIST)
    if not can_view_orders:
        qs = qs.exclude(content_type=ContentType.objects.get_for_model(Order))
    if not can_view_vouchers:
        qs = qs.exclude(content_type=ContentType.objects.get_for_model(Voucher))
    if not can_change_event_settings:
        allowed_types = [
            ContentType.objects.get_for_model(Voucher),
            ContentType.objects.get_for_model(Order),
        ]
        if request.user.has_event_permission(request.organizer, request.event, 'can_change_items', request=request):
            allowed_types += [
                ContentType.objects.get_for_model(Product),
                ContentType.objects.get_for_model(ProductCategory),
                ContentType.objects.get_for_model(Quota),
                ContentType.objects.get_for_model(Question),
            ]
        qs = qs.filter(content_type__in=allowed_types)

    a_qs = request.event.requiredaction_set.filter(done=False)

    ctx = {
        'widgets': rearrange(widgets),
        'logs': qs[:5],
        'subevent': subevent,
        'actions': a_qs[:5] if can_change_orders else [],
        'comment_form': CommentForm(
            initial={'comment': request.event.comment},
            readonly=not can_change_event_settings,
        ),
        'can_view_orders': can_view_orders,
    }

    if can_view_orders:
        ctx.update(get_statistics_context(request, subevent=subevent))

    ctx['at_a_glance'] = get_dashboard_kpi_context(
        request, subevent, can_view_orders, can_change_event_settings
    )

    ctx['sales_capacity'] = get_dashboard_sales_context(
        request,
        subevent,
        can_view_orders,
        request.user.has_event_permission(request.organizer, request.event, 'can_change_items', request=request),
    )

    ctx['has_overpaid_orders'] = (
        can_view_orders
        and Order.annotate_overpayments(request.event.orders)
        .filter(
            Q(~Q(status=Order.STATUS_CANCELED) & Q(pending_sum_t__lt=0))
            | Q(Q(status=Order.STATUS_CANCELED) & Q(pending_sum_rc__lt=0))
        )
        .exists()
    )
    ctx['has_pending_orders_with_full_payment'] = (
        can_view_orders
        and Order.annotate_overpayments(request.event.orders)
        .filter(
            Q(status__in=(Order.STATUS_EXPIRED, Order.STATUS_PENDING))
            & Q(pending_sum_t__lte=0)
            & Q(require_approval=False)
        )
        .exists()
    )
    ctx['has_pending_refunds'] = (
        can_view_orders
        and OrderRefund.objects.filter(
            order__event=request.event,
            state__in=(
                OrderRefund.REFUND_STATE_CREATED,
                OrderRefund.REFUND_STATE_EXTERNAL,
            ),
        ).exists()
    )
    ctx['has_pending_approvals'] = (
        can_view_orders and request.event.orders.filter(status=Order.STATUS_PENDING, require_approval=True).exists()
    )
    ctx['has_cancellation_requests'] = (
        can_view_orders and CancellationRequest.objects.filter(order__event=request.event).exists()
    )

    for a in ctx['actions']:
        a.display = a.display(request)

    ctx['timeline'] = [
        {
            'date': t.datetime.astimezone(ZoneInfo(request.event.timezone)).date(),
            'entry': t,
            'time': t.datetime.astimezone(ZoneInfo(request.event.timezone)),
        }
        for t in timeline_for_event(request.event, subevent)
    ]
    ctx['today'] = now().astimezone(ZoneInfo(request.event.timezone)).date()
    ctx['nearly_now'] = now().astimezone(ZoneInfo(request.event.timezone)) - timedelta(seconds=20)
    ctx['organizer_teams'] = request.organizer.teams.values_list('id', 'name')
    resp = render(request, 'pretixcontrol/event/index.html', ctx)
    if can_view_orders and ctx.get('stats_has_orders'):
        resp['Content-Security-Policy'] = "script-src 'unsafe-eval'; style-src 'unsafe-inline'"
        resp._csp_update = {'script-src': ["'unsafe-eval'"], 'style-src': ["'unsafe-inline'"]}
    return resp


def event_index_widgets_lazy(request, organizer, event):
    subevent = None
    if request.GET.get('subevent', '') != '' and request.event.has_subevents:
        i = request.GET.get('subevent', '')
        try:
            subevent = request.event.subevents.get(pk=i)
        except SubEvent.DoesNotExist:
            pass

    can_view_orders = request.user.has_event_permission(
        request.organizer, request.event, 'can_view_orders', request=request
    )

    widgets = []
    if can_view_orders:
        for r, result in event_dashboard_widgets.send(
            sender=request.event,
            subevent=subevent,
            lazy=False,
            request=request,
        ):
            widgets.extend(result)

    return JsonResponse({'widgets': widgets})


def annotated_event_query(request, lazy=False):
    active_orders = (
        Order.objects.filter(event=OuterRef('pk'), status__in=[Order.STATUS_PENDING, Order.STATUS_PAID])
        .order_by()
        .values('event')
        .annotate(c=Count('*'))
        .values('c')
    )

    required_actions = RequiredAction.objects.filter(event=OuterRef('pk'), done=False)
    qs = request.user.get_events_with_any_permission(request)
    if not lazy:
        qs = qs.annotate(
            order_count=Subquery(active_orders, output_field=IntegerField()),
            has_ra=Exists(required_actions),
        )
    qs = qs.annotate(
        min_from=Min('subevents__date_from'),
        max_from=Max('subevents__date_from'),
        max_to=Max('subevents__date_to'),
        max_fromto=Greatest(Max('subevents__date_to'), Max('subevents__date_from')),
    ).annotate(
        order_to=Coalesce('max_fromto', 'max_to', 'max_from', 'date_to', 'date_from'),
    )
    return qs


def widgets_for_event_qs(request, qs, user, nmax, lazy=False):
    widgets = []

    # Get set of events where we have the permission to show the # of orders
    if not lazy:
        events_with_orders = set(
            qs.filter(
                Q(
                    organizer_id__in=user.teams.filter(all_events=True, can_view_orders=True).values_list(
                        'organizer', flat=True
                    )
                )
                | Q(id__in=user.teams.filter(can_view_orders=True).values_list('limit_events__id', flat=True))
            ).values_list('id', flat=True)
        )

    tpl = """
        <a href="{url}" class="event">
            <div class="name">{event}</div>
            <div class="daterange">{daterange}</div>
            <div class="times">{times}</div>
        </a>
        <div class="bottomrow">
            {orders}
            <a href="{url}" class="status-{statusclass}">
                {status}
            </a>
        </div>
    """

    if lazy:
        events = qs[:nmax]
    else:
        events = qs.prefetch_related('_settings_objects', 'organizer___settings_objects').select_related('organizer')[
            :nmax
        ]
    for event in events:
        if not lazy:
            tzname = event.cache.get_or_set('timezone', lambda: event.settings.timezone)
            tz = ZoneInfo(tzname)
            if event.has_subevents:
                if event.min_from is None:
                    dr = pgettext('subevent', 'No dates')
                else:
                    dr = daterange(
                        (event.min_from).astimezone(tz),
                        (event.max_fromto or event.max_to or event.max_from).astimezone(tz),
                    )
            else:
                if event.date_to:
                    dr = daterange(event.date_from.astimezone(tz), event.date_to.astimezone(tz))
                else:
                    dr = date_format(event.date_from.astimezone(tz), 'DATE_FORMAT')

            if event.has_ra:
                status = ('danger', _('Action required'))
            elif not event.live:
                status = ('warning', _('Shop disabled'))
            elif event.presale_has_ended:
                status = ('default', _('Sale over'))
            elif not event.presale_is_running:
                status = ('default', _('Soon'))
            else:
                status = ('success', _('On sale'))

        widgets.append(
            {
                'content': tpl.format(
                    event=escape(event.name),
                    times=_('Event series')
                    if event.has_subevents
                    else (
                        (
                            (date_format(event.date_admission.astimezone(tz), 'TIME_FORMAT') + ' / ')
                            if event.date_admission and event.date_admission != event.date_from
                            else ''
                        )
                        + (date_format(event.date_from.astimezone(tz), 'TIME_FORMAT') if event.date_from else '')
                    )
                    + (
                        ' <span class="fa fa-globe text-muted" data-toggle="tooltip" title="{}"></span>'.format(tzname)
                        if tzname != request.timezone and not event.has_subevents
                        else ''
                    ),
                    url=reverse(
                        'control:event.index',
                        kwargs={'event': event.slug, 'organizer': event.organizer.slug},
                    ),
                    orders=(
                        '<a href="{orders_url}" class="orders">{orders_text}</a>'.format(
                            orders_url=reverse(
                                'control:event.orders',
                                kwargs={
                                    'event': event.slug,
                                    'organizer': event.organizer.slug,
                                },
                            ),
                            orders_text=ngettext('{num} order', '{num} orders', event.order_count or 0).format(
                                num=event.order_count or 0
                            ),
                        )
                        if user.has_active_staff_session(request.session.session_key) or event.pk in events_with_orders
                        else ''
                    ),
                    daterange=dr,
                    status=status[1],
                    statusclass=status[0],
                )
                if not lazy
                else '',
                'display_size': 'small',
                'lazy': 'event-{}'.format(event.pk),
                'priority': 100,
                'container_class': 'widget-container widget-container-event',
            }
        )
        """
            {% if not e.live %}
                <span class="label label-danger">{% trans "Shop disabled" %}</span>
            {% elif e.presale_has_ended %}
                <span class="label label-warning">{% trans "Presale over" %}</span>
            {% elif not e.presale_is_running %}
                <span class="label label-warning">{% trans "Presale not started" %}</span>
            {% else %}
                <span class="label label-success">{% trans "On sale" %}</span>
            {% endif %}
        """
    return widgets


def user_index_widgets_lazy(request):
    widgets = []
    widgets += widgets_for_event_qs(
        request,
        annotated_event_query(request)
        .filter(
            Q(has_subevents=False)
            & Q(
                Q(Q(date_to__isnull=True) & Q(date_from__gte=now()))
                | Q(Q(date_to__isnull=False) & Q(date_to__gte=now()))
            )
        )
        .order_by('date_from', 'order_to', 'pk'),
        request.user,
        7,
    )
    widgets += widgets_for_event_qs(
        request,
        annotated_event_query(request)
        .filter(
            Q(has_subevents=False)
            & Q(
                Q(Q(date_to__isnull=True) & Q(date_from__lt=now())) | Q(Q(date_to__isnull=False) & Q(date_to__lt=now()))
            )
        )
        .order_by('-order_to', 'pk'),
        request.user,
        8,
    )
    widgets += widgets_for_event_qs(
        request,
        annotated_event_query(request).filter(has_subevents=True).order_by('-order_to', 'pk'),
        request.user,
        8,
    )
    return JsonResponse({'widgets': widgets})


def user_index(request):
    widgets = []
    for r, result in user_dashboard_widgets.send(request, user=request.user):
        widgets.extend(result)

    ctx = {
        'widgets': rearrange(widgets),
        'can_create_event': request.user.teams.filter(can_create_events=True).exists(),
        'event_series_creation_enabled': is_event_series_creation_enabled(request),
        'meetup_creation_enabled': is_meetup_creation_enabled(request),
        'upcoming': widgets_for_event_qs(
            request,
            annotated_event_query(request, lazy=True)
            .filter(
                Q(has_subevents=False)
                & Q(
                    Q(Q(date_to__isnull=True) & Q(date_from__gte=now()))
                    | Q(Q(date_to__isnull=False) & Q(date_to__gte=now()))
                )
            )
            .order_by('date_from', 'order_to', 'pk'),
            request.user,
            7,
            lazy=True,
        ),
        'past': widgets_for_event_qs(
            request,
            annotated_event_query(request, lazy=True)
            .filter(
                Q(has_subevents=False)
                & Q(
                    Q(Q(date_to__isnull=True) & Q(date_from__lt=now()))
                    | Q(Q(date_to__isnull=False) & Q(date_to__lt=now()))
                )
            )
            .order_by('-order_to', 'pk'),
            request.user,
            8,
            lazy=True,
        ),
        'series': widgets_for_event_qs(
            request,
            annotated_event_query(request, lazy=True).filter(has_subevents=True).order_by('-order_to', 'pk'),
            request.user,
            8,
            lazy=True,
        ),
    }
    return render(request, 'pretixcontrol/dashboard.html', ctx)


def rearrange(widgets: list):
    """
    Sort widget boxes according to priority.
    """
    mapping = {
        'small': 1,
        'big': 2,
        'full': 3,
    }

    def sort_key(element):
        return (
            element.get('priority', 1),
            mapping.get(element.get('display_size', 'small'), 1),
        )

    return sorted(widgets, key=sort_key, reverse=True)
