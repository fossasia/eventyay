"""Structured, permission-gated data for the Tickets dashboard."""

import datetime
import json
from decimal import Decimal
from urllib.parse import urlencode

from django.db.models import Count, Exists, OuterRef, Prefetch, Q, Sum, Value, prefetch_related_objects
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.translation import gettext_lazy as _
from django_scopes import scope

from eventyay.base.models import (
    Order,
    OrderPosition,
    Product,
    Quota,
    SubEventProduct,
    SubEventProductVariation,
    WaitingListEntry,
)
from eventyay.base.services.quotas import QuotaAvailability


def _url(event, name, *, filters=None, **kwargs):
    url = reverse(name, kwargs={'organizer': event.organizer.slug, 'event': event.slug, **kwargs})
    return f'{url}?{urlencode(filters)}' if filters else url


def _total(values):
    # An unlimited quota makes the aggregate of quota assignments unlimited.
    return None if any(value is None for value in values) else sum(values)


def _quota_member_state(product, variation, subevent, now_dt, disabled_products, disabled_variations, quota_cache):
    subevent_id = subevent.pk if subevent else None
    if not product.active or (subevent_id, product.pk) in disabled_products:
        return 'disabled'
    if variation is not None and (not variation.active or (subevent_id, variation.pk) in disabled_variations):
        return 'disabled'
    if not product.is_available_by_time(now_dt) or (
        variation is not None
        and not variation.is_available_by_time(now_dt, subevent=subevent, _quota_cache=quota_cache)
    ):
        return 'unavailable'
    if product.hide_without_voucher or (
        product.hidden_if_available_id
        and quota_cache.get(product.hidden_if_available_id, (None, None))[0] == Quota.AVAILABILITY_OK
    ):
        return 'hidden'
    return None


def _quota_rows(event, subevent):
    quotas = event.quotas.all()
    if subevent is not None:
        quotas = quotas.filter(subevent=subevent)
    quotas = list(
        quotas.select_related('subevent', 'event').prefetch_related(
            Prefetch('products__hidden_if_available', queryset=Quota.objects.select_related('event')),
            Prefetch('variations__product__hidden_if_available', queryset=Quota.objects.select_related('event')),
            'variations__product__event',
        )
    )
    members = {}
    for quota in quotas:
        variations = list(quota.variations.all())
        variation_parents = {variation.product_id for variation in variations}
        # QuotaForm stores each selected variation as well as its parent product.
        members[quota] = [(product, None) for product in quota.products.all() if product.pk not in variation_parents]
        members[quota].extend((variation.product, variation) for variation in variations)
    hidden_dependencies = {
        product.hidden_if_available
        for assignments in members.values()
        for product, _variation in assignments
        if product.hidden_if_available_id and product.hidden_if_available.event_id == event.pk
    }
    date_ids = {q.subevent_id for q in quotas if q.subevent_id is not None}
    disabled_products = (
        set(
            SubEventProduct.objects.filter(
                subevent_id__in=date_ids,
                disabled=True,
            ).values_list('subevent_id', 'product_id')
        )
        if date_ids
        else set()
    )
    disabled_variations = (
        set(
            SubEventProductVariation.objects.filter(
                subevent_id__in=date_ids,
                disabled=True,
            ).values_list('subevent_id', 'variation_id')
        )
        if date_ids
        else set()
    )
    now_dt = timezone.now()
    future_stages = [
        variation
        for assignments in members.values()
        for product, variation in assignments
        if variation is not None
        and product.start_next_variation_on_sellout
        and variation.available_from
        and variation.available_from > now_dt
    ]
    # Use the same quota snapshot for each predecessor, including when no quota
    # is assigned on a particular date. Never query or close quotas per member.
    prefetch_related_objects(
        future_stages,
        'product__variations',
        Prefetch(
            'product__variations__quotas',
            queryset=event.quotas.filter(pk__in=[quota.pk for quota in quotas]),
            to_attr='_prefetched_quotas',
        ),
    )
    availability = QuotaAvailability(full_results=True)
    availability.queue(*(set(quotas) | hidden_dependencies))
    availability.compute(now_dt=now_dt, close_quotas=False)
    # The variation sellout rule can consult the same read-only quota snapshot.
    quota_cache = {q.pk: result for q, result in availability.results.items()}
    state_labels = {'disabled': _('Disabled'), 'unavailable': _('Unavailable'), 'hidden': _('Hidden')}
    rows = []
    for quota in quotas:
        status, left = availability.results[quota]
        paid = availability.count_paid_orders[quota]
        pending = availability.count_pending_orders[quota]
        product_states = [
            (
                str(product) if variation is None else f'{product} – {variation}',
                _quota_member_state(
                    product, variation, quota.subevent, now_dt, disabled_products, disabled_variations, quota_cache
                ),
            )
            for product, variation in members[quota]
        ]
        states = {state for name, state in product_states}
        # A shared quota can still be available when only some members are
        # disabled. Keep member-specific restrictions visible in that case.
        all_unavailable = not states or None not in states
        unavailable_state = next(iter(states)) if len(states) == 1 else 'unavailable'
        # Warn at 10% or less of finite capacity, leaving exhausted, unused
        # and unlimited quotas out of the low-capacity warning.
        low_capacity = (
            not quota.closed
            and not all_unavailable
            and quota.size is not None
            and left is not None
            and 0 < left * 10 <= quota.size
        )
        # Pending orders can exhaust capacity before any payment is confirmed.
        # Voucher/waiting-list reservations share AVAILABILITY_ORDERED, so
        # check actual active order positions (excluding released exits).
        orders_exhausted = (
            not quota.closed
            and not all_unavailable
            and status == Quota.AVAILABILITY_ORDERED
            and quota.size is not None
            and left == 0
            and pending > 0
            and paid + pending - availability.count_exited_orders[quota] >= quota.size
        )
        if quota.closed:
            label, severity = _('Closed'), 'default'
        elif status == Quota.AVAILABILITY_GONE:
            label, severity = _('Sold out'), 'danger'
        elif status == Quota.AVAILABILITY_ORDERED:
            label, severity = _('Reserved by orders'), 'warning'
        elif status == Quota.AVAILABILITY_RESERVED:
            label, severity = _('Reserved'), 'warning'
        elif all_unavailable:
            label, severity = state_labels[unavailable_state], 'default'
        elif quota.size is None:
            label, severity = _('Unlimited'), 'success'
        elif low_capacity:
            label, severity = _('Limited'), 'warning'
        else:
            label, severity = _('Available'), 'success'
        rows.append(
            {
                'name': quota.name,
                'subevent': quota.subevent,
                'products': [{'name': name, 'status': state_labels.get(state)} for name, state in product_states],
                'paid': paid,
                'pending': pending,
                'ordered': paid + pending,
                'remaining': left,
                'capacity': quota.size,
                'status': label,
                'severity': severity,
                'low_capacity': low_capacity,
                'orders_exhausted': orders_exhausted,
                'url': _url(event, 'control:event.products.quotas.show', quota=quota.pk),
                'ordered_url': _url(event, 'control:event.orders', filters={'quota': quota.pk, 'status': 'np'}),
                'paid_url': _url(
                    event, 'control:event.orders', filters={'quota': quota.pk, 'status': Order.STATUS_PAID}
                ),
                'pending_url': _url(
                    event, 'control:event.orders', filters={'quota': quota.pk, 'status': Order.STATUS_PENDING}
                ),
            }
        )
    return rows, {
        'ordered': sum(row['ordered'] for row in rows),
        'paid': sum(row['paid'] for row in rows),
        'pending': sum(row['pending'] for row in rows),
        'remaining': _total([row['remaining'] for row in rows]),
        'capacity': _total([row['capacity'] for row in rows]),
    }


def _batch_position_counts(queries):
    # UNION ALL the list-specific counts, not all individual attendees, so
    # even a large event returns just one count per list in a single query.
    grouped = [
        queryset.order_by()
        .values('order__event_id')
        .annotate(dashboard_count=Count('pk'), dashboard_list=Value(list_id))
        .values_list('dashboard_list', 'dashboard_count')
        for list_id, queryset in queries
    ]
    if not grouped:
        return {}
    return dict(grouped[0].union(*grouped[1:], all=True) if len(grouped) > 1 else grouped[0])


def _checkin_rows(event, subevent):
    checkin_lists = event.checkin_lists.all()
    if subevent is not None:
        checkin_lists = checkin_lists.filter(subevent=subevent)
    checkin_lists = list(checkin_lists.select_related('subevent', 'event'))
    # Keep list-specific eligibility and entry/exit semantics without a
    # separate database round trip per list. The selected-date view includes
    # only that date's lists, matching the existing tickets dashboard.
    eligible = [(cl.pk, cl.positions) for cl in checkin_lists]
    inside = [(cl.pk, cl.positions_inside) for cl in checkin_lists]
    totals = _batch_position_counts(eligible)
    present_counts = _batch_position_counts(inside)
    rows = []
    for checkin_list in checkin_lists:
        total = totals.get(checkin_list.pk, 0)
        checked_in = present_counts.get(checkin_list.pk, 0)
        url = _url(event, 'control:event.orders.checkinlists.show', list=checkin_list.pk)
        rows.append(
            {
                'name': checkin_list.name,
                'subevent': checkin_list.subevent,
                'checked_in': checked_in,
                'total': total,
                'percent': round(100 * checked_in / total, 1) if total else 0,
                'url': url,
                'present_url': f'{url}?status=2',
            }
        )
    # A position may belong to multiple lists. Count it only once across lists.
    if len(rows) > 1:
        eligible_ids = [qs.order_by().values_list('pk', flat=True) for _, qs in eligible]
        inside_ids = [qs.order_by().values_list('pk', flat=True) for _, qs in inside]
        total = eligible_ids[0].union(*eligible_ids[1:]).count()
        checked_in = inside_ids[0].union(*inside_ids[1:]).count()
    elif rows:
        total, checked_in = rows[0]['total'], rows[0]['checked_in']
    else:
        total = checked_in = 0
    return rows, {
        'checked_in': checked_in,
        'total': total,
        'percent': round(100 * checked_in / total, 1) if total else 0,
    }


def _order_counts(event, subevent):
    orders = event.orders.all()
    if subevent is not None:
        # Canceled orders retain historical positions, unlike the active
        # positions used by the attendee and quota metrics.
        active_positions = OrderPosition.objects.filter(order=OuterRef('pk'), subevent=subevent)
        historical_positions = OrderPosition.all.filter(order=OuterRef('pk'), subevent=subevent)
        orders = orders.filter(
            (Q(status=Order.STATUS_CANCELED) & Exists(historical_positions))
            | (~Q(status=Order.STATUS_CANCELED) & Exists(active_positions))
        )
    return orders.aggregate(
        paid=Count('pk', filter=Q(status=Order.STATUS_PAID)),
        pending=Count('pk', filter=Q(status=Order.STATUS_PENDING)),
        canceled=Count('pk', filter=Q(status=Order.STATUS_CANCELED)),
    )


def ticket_dashboard_context(event, subevent=None):
    with scope(organizer=event.organizer, event=event):
        positions = OrderPosition.objects.filter(order__event=event)
        waiting_list = WaitingListEntry.objects.filter(event=event, voucher__isnull=True)
        if subevent is not None:
            positions = positions.filter(subevent=subevent)
            waiting_list = waiting_list.filter(subevent=subevent)
        attendees = positions.filter(product__admission=True).aggregate(
            ordered=Count('pk', filter=Q(order__status__in=(Order.STATUS_PAID, Order.STATUS_PENDING))),
            paid=Count('pk', filter=Q(order__status=Order.STATUS_PAID)),
        )
        if subevent is not None:
            total_revenue = positions.filter(order__status=Order.STATUS_PAID).aggregate(total=Sum('price'))['total']
        else:
            total_revenue = event.orders.filter(status=Order.STATUS_PAID).aggregate(total=Sum('total'))['total']
        current_time = timezone.now()
        active_products = (
            Product.objects.filter(event=event, active=True)
            .filter(
                (Q(available_until__isnull=True) | Q(available_until__gte=current_time))
                & (Q(available_from__isnull=True) | Q(available_from__lte=current_time))
            )
            .count()
        )
        sales_rows, sales_total = _quota_rows(event, subevent)
        checkin_rows, checkin_total = _checkin_rows(event, subevent)
        filters = {'subevent': subevent.pk} if subevent is not None else {}
        shop_status = event.ticket_component_presale_status
        # Do not imply a real public sale while the component runs in test mode.
        if shop_status['is_live'] and not event.testmode and not event.private_testmode_tickets_enabled:
            selected = subevent or event
            if selected.presale_has_ended:
                shop_status = {**shop_status, 'class': 'off', 'text': _('Sale over')}
            elif not selected.presale_is_running:
                shop_status = {**shop_status, 'class': 'off', 'text': _('Presale has not started')}
        return {
            'shop_status': shop_status,
            'attendees': attendees,
            'order_counts': _order_counts(event, subevent),
            'revenue': total_revenue or Decimal('0.00'),
            'waiting_list': waiting_list.count(),
            'active_products': active_products,
            'sales_rows': sales_rows,
            'sales_total': sales_total,
            'checkin_rows': checkin_rows,
            'checkin_total': checkin_total,
            'orders_link': _url(event, 'control:event.orders', filters={**filters, 'status': 'np'}),
            'paid_link': _url(event, 'control:event.orders', filters={**filters, 'status': Order.STATUS_PAID}),
            'pending_link': _url(event, 'control:event.orders', filters={**filters, 'status': Order.STATUS_PENDING}),
            'canceled_link': _url(event, 'control:event.orders', filters={**filters, 'status': Order.STATUS_CANCELED}),
            'revenue_link': _url(event, 'control:event.orders.overview', filters=filters),
            'waiting_link': _url(event, 'control:event.orders.waitinglist', filters={**filters, 'status': 'w'}),
            'checkin_link': _url(event, 'control:event.orders.checkinlists', filters=filters),
            'quotas_link': _url(event, 'control:event.products.quotas', filters=filters),
        }


def filter_statistics_range(request, context):
    """Filter cached time-based datasets without altering the original cached values."""
    selected = request.GET.get('chart_range', 'all')
    start = end = None
    if selected in ('7', '30'):
        end = timezone.localdate()
        start = end - datetime.timedelta(days=int(selected) - 1)
    elif selected == 'custom':
        try:
            start = parse_date(request.GET.get('chart_from', ''))
            end = parse_date(request.GET.get('chart_to', ''))
        except ValueError:
            pass
        if not start or not end or start > end:
            context['chart_range_error'] = _('Choose a valid start and end date.')
            start = end = None
            context.update(stats_obd_data='[]', stats_rev_data='[]', stats_obp_data='[]')
    else:
        selected = 'all'
    context.update(chart_range=selected, chart_from=start, chart_to=end)
    if start is None or end is None:
        return
    first, last = start.isoformat(), end.isoformat()
    for key in ('stats_obd_data', 'stats_rev_data'):
        rows = json.loads(context[key])
        # Revenue is cumulative; subtract the opening balance to display
        # revenue within the selected period, not earlier transactions.
        opening = 0
        if key == 'stats_rev_data':
            for row in rows:
                if row['date'] >= first:
                    break
                opening = row['revenue']
        filtered = [row for row in rows if first <= row['date'] <= last]
        if key == 'stats_rev_data':
            for row in filtered:
                row['revenue'] = round(row['revenue'] - opening, 2)
        context[key] = json.dumps(filtered)

    if 'stats_obp_data' in context:
        event = request.event
        with scope(organizer=event.organizer, event=event):
            positions = OrderPosition.objects.filter(order__event=event, order__datetime__date__range=(start, end))
            if context.get('subevent') is not None:
                positions = positions.filter(subevent=context['subevent'])
            # Read the names and counts from a single database snapshot.
            # A concurrent product/order change must not leave a count without a name.
            counts = (
                positions.values('product', 'product__name', 'product__internal_name')
                .annotate(
                    ordered=Count('pk'),
                    paid=Count('pk', filter=Q(order__status=Order.STATUS_PAID)),
                    pending=Count('pk', filter=Q(order__status=Order.STATUS_PENDING)),
                )
                .order_by()
            )
            data = []
            for row in counts:
                # Preserve Product.__str__: internal name first, otherwise localized name.
                name = str(row['product__internal_name'] or row['product__name'])
                short_name = name if len(name) < 15 else name[:15] + '…'
                data.append(
                    {
                        'item': name,
                        'item_short': short_name,
                        'product': name,
                        'product_short': short_name,
                        'ordered': row['ordered'],
                        'paid': row['paid'],
                        'pending': row['pending'],
                    }
                )
            context['stats_obp_data'] = json.dumps(data)
