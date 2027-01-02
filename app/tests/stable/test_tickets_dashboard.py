import datetime
import json
import os
import uuid
from decimal import Decimal
from zoneinfo import ZoneInfo

import fakeredis
import pytest
from bs4 import BeautifulSoup
from django.db import connection, transaction
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.timezone import now
from django_redis import get_redis_connection
from django_scopes import scope
from rest_framework.test import APIClient

from eventyay.base.models import (
    CartPosition,
    Checkin,
    Event,
    Order,
    OrderPayment,
    OrderPosition,
    Quota,
    SubEventProduct,
    SubEventProductVariation,
    WaitingListEntry,
)
from eventyay.base.services.orders import OrderError, deny_order, extend_order, mark_order_pending, reactivate_order
from eventyay.control.signals import event_dashboard_top, event_dashboard_widgets
from eventyay.control.ticket_dashboard import _checkin_rows, _quota_rows, filter_statistics_range


@pytest.fixture(autouse=True)
def dashboard_site_url(settings):
    settings.SITE_URL = 'https://testserver'


def dashboard_url(event):
    return reverse('control:event.index', kwargs={'organizer': event.organizer.slug, 'event': event.slug})


@pytest.fixture
def ticket_sales(event):
    with scope(organizer=event.organizer, event=event):
        product = event.products.create(name='Admission', admission=True, default_price=20)
        variant_product = event.products.create(name='Workshop', default_price=5)
        variation = variant_product.variations.create(value='Morning')
        quota = event.quotas.create(name='Admission quota', size=3)
        quota.products.add(product, variant_product)
        quota.variations.add(variation)
        unlimited = event.quotas.create(name='Unlimited quota', size=None)
        unlimited.products.add(product)
        paid = event.orders.create(status=Order.STATUS_PAID, datetime=now(), expires=now(), total=25)
        paid_position = OrderPosition.objects.create(order=paid, product=product, price=20)
        OrderPosition.objects.create(order=paid, product=variant_product, variation=variation, price=5)
        pending = event.orders.create(
            status=Order.STATUS_PENDING, datetime=now(), expires=now(), total=20, require_approval=True
        )
        pending_position = OrderPosition.objects.create(order=pending, product=product, price=20)
        # Both check-in lists contain the same paid ticket. A pending ticket is
        # eligible on just one list and has an exit after its entry.
        first = event.checkin_lists.create(name='First', all_products=False)
        first.limit_products.add(product)
        second = event.checkin_lists.create(name='Second', all_products=False, include_pending=True)
        second.limit_products.add(product)
        Checkin.objects.create(position=paid_position, list=first)
        Checkin.objects.create(position=paid_position, list=second)
        Checkin.objects.create(position=pending_position, list=second, datetime=now() - datetime.timedelta(minutes=1))
        Checkin.objects.create(position=pending_position, list=second, type=Checkin.TYPE_EXIT, datetime=now())
        WaitingListEntry.objects.create(event=event, product=product, email='waiting@example.test')
        return quota, unlimited, first, second


@pytest.mark.django_db
def test_tickets_dashboard_uses_shared_styles_and_preserves_metrics(organizer_client, event, ticket_sales):
    url = dashboard_url(event)
    response = organizer_client.get(url)
    assert response.status_code == 200
    summary = response.context['ticket_dashboard']
    assert summary['attendees'] == {'ordered': 2, 'paid': 1}
    assert summary['revenue'] == Decimal('25')
    assert summary['waiting_list'] == 1
    rows = {row['name']: row for row in summary['sales_rows']}
    assert rows['Admission quota']['ordered'] == 3
    assert rows['Admission quota']['paid'] == 2
    assert rows['Admission quota']['pending'] == 1
    assert rows['Admission quota']['remaining'] == 0
    assert rows['Admission quota']['severity'] == 'warning'
    assert rows['Unlimited quota']['paid'] == 1
    assert rows['Unlimited quota']['pending'] == 1
    assert summary['sales_total']['capacity'] is None
    checkins = {row['name']: row for row in summary['checkin_rows']}
    assert (checkins['First']['checked_in'], checkins['First']['total']) == (1, 1)
    assert (checkins['Second']['checked_in'], checkins['Second']['total']) == (1, 2)
    assert summary['checkin_total'] == {'checked_in': 1, 'total': 2, 'percent': 50.0}
    soup = BeautifulSoup(response.content, 'html.parser')
    assert soup.select_one('link[href$="eventyay-common/css/common_dashboard.css"]')
    assert len(soup.select('.td-dashboard .td-kpi-card')) == 6
    assert soup.select_one('#ticket-action-heading').get_text(strip=True) == 'Action required'
    assert soup.select_one('a[href$="?status=pa"]')
    assert soup.select_one('#ticket-capacity-title')
    assert soup.select_one('#ticket-checkin-title')
    assert soup.select_one('#obd_chart')
    old = now().date() - datetime.timedelta(days=10)
    filtered = organizer_client.get(
        url, {'chart_range': 'custom', 'chart_from': old.isoformat(), 'chart_to': old.isoformat()}
    )
    assert filtered.status_code == 200
    assert json.loads(filtered.context['stats_obp_data']) == []
    assert json.loads(filtered.context['stats_obd_data']) == []
    assert soup.select_one('#ticket-note-title')
    assert soup.select_one('#ticket-log-heading')
    assert soup.select_one('a[href$="/logs/"]')
    section_ids = [section.get('aria-labelledby') for section in soup.select('.tickets-dashboard > section')]
    assert section_ids.index('ticket-checkin-title') < section_ids.index('ticket-analytics-title')
    assert section_ids.index('ticket-analytics-title') < section_ids.index('ticket-note-title')
    assert section_ids.index('ticket-note-title') < section_ids.index('ticket-log-heading')
    assert soup.select_one('.tickets-dashboard details .dashboard.custom')


@pytest.mark.django_db
def test_tickets_dashboard_series_and_filtered_links(organizer_client, event):
    with scope(organizer=event.organizer, event=event):
        event.has_subevents = True
        event.save(update_fields=['has_subevents'])
        product = event.products.create(name='Admission', admission=True, default_price=20)
        first = event.subevents.create(name='First date', date_from=event.date_from)
        second = event.subevents.create(name='Second date', date_from=event.date_to)
        for date in (first, second):
            quota = event.quotas.create(name=str(date.name), subevent=date, size=10)
            quota.products.add(product)
            order = event.orders.create(status=Order.STATUS_PAID, datetime=now(), expires=now(), total=25)
            OrderPosition.objects.create(order=order, product=product, subevent=date, price=20)
            event.checkin_lists.create(name=str(date.name), subevent=date)
            WaitingListEntry.objects.create(
                event=event, product=product, subevent=date, email=f'{date.pk}@example.test'
            )
    all_dates = organizer_client.get(dashboard_url(event)).context['ticket_dashboard']
    assert all_dates['attendees']['ordered'] == 2
    assert all_dates['revenue'] == 50
    assert all_dates['waiting_list'] == 2
    assert len(all_dates['sales_rows']) == len(all_dates['checkin_rows']) == 2
    filtered = organizer_client.get(dashboard_url(event), {'subevent': second.pk}).context['ticket_dashboard']
    assert filtered['attendees']['ordered'] == 1
    assert filtered['revenue'] == 20  # Position value; order-level fees are not allocated to a date.
    assert filtered['waiting_list'] == 1
    assert [row['name'] for row in filtered['sales_rows']] == [str(second.name)]
    assert [row['name'] for row in filtered['checkin_rows']] == [str(second.name)]
    assert f'subevent={second.pk}' in filtered['waiting_link']
    assert f'subevent={second.pk}' in filtered['orders_link']
    assert f'subevent={second.pk}' in filtered['checkin_link']
    assert f'subevent={second.pk}' in filtered['quotas_link']


@pytest.mark.django_db
def test_tickets_dashboard_permission_and_note(organizer_client, event, team, ticket_sales):
    url = dashboard_url(event)
    note_url = reverse('control:event.comment', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    result = organizer_client.post(note_url, {'comment': 'Existing private note'})
    assert result.status_code == 302
    event.refresh_from_db()
    assert event.comment == 'Existing private note'
    team.can_change_items = False
    team.can_change_event_settings = False
    team.save(update_fields=['can_change_items', 'can_change_event_settings'])
    response = organizer_client.get(url)
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    assert soup.select_one('.td-status-card').name == 'div'
    assert not soup.select_one('#ticket-capacity-title').parent.parent.select_one('a[href*="/quotas/"]')
    assert soup.select_one('textarea[name="comment"][readonly]')
    assert not soup.find('button', string=lambda s: s and 'Save note' in s)
    team.can_view_orders = False
    team.can_change_orders = False
    team.can_change_event_settings = True
    team.save(update_fields=['can_view_orders', 'can_change_orders', 'can_change_event_settings'])
    response = organizer_client.get(url)
    assert response.status_code == 200
    assert 'ticket_dashboard' not in response.context
    assert b'id="ticket-capacity-title"' not in response.content
    assert b'id="obd_chart"' not in response.content


@pytest.mark.django_db
def test_plugin_widgets_are_retained(organizer_client, event):
    def receiver(sender, **kwargs):
        return [{'content': 'Custom plugin dashboard widget', 'display_size': 'small'}]

    receiver.__module__ = 'eventyay.control.views.dashboards'
    event_dashboard_widgets.connect(receiver, weak=False)
    try:
        response = organizer_client.get(dashboard_url(event))
        assert response.status_code == 200
        soup = BeautifulSoup(response.content, 'html.parser')
        widgets = soup.select('.tickets-dashboard .event-overview-widgets')
        assert len(widgets) == 1
        assert widgets[0].get_text(strip=True).count('Custom plugin dashboard widget') == 1
        assert b'id="ticket-action-heading"' not in response.content
    finally:
        event_dashboard_widgets.disconnect(receiver)


def test_date_range_slices_chart_data_and_adjusts_revenue_opening_balance():
    request = RequestFactory().get('/', {'chart_range': 'custom', 'chart_from': '2026-01-02', 'chart_to': '2026-01-03'})
    ctx = {
        'stats_obd_data': json.dumps([{'date': '2026-01-01', 'ordered': 1}, {'date': '2026-01-02', 'ordered': 2}]),
        'stats_rev_data': json.dumps([{'date': '2026-01-01', 'revenue': 20}, {'date': '2026-01-02', 'revenue': 50}]),
    }
    filter_statistics_range(request, ctx)
    assert json.loads(ctx['stats_obd_data']) == [{'date': '2026-01-02', 'ordered': 2}]
    assert json.loads(ctx['stats_rev_data']) == [{'date': '2026-01-02', 'revenue': 30}]


@pytest.mark.parametrize(
    'dates',
    [
        {},
        {'chart_from': 'invalid', 'chart_to': '2026-01-02'},
        {'chart_from': '2026-01-03', 'chart_to': '2026-01-02'},
    ],
)
def test_invalid_custom_range_clears_all_datasets(dates):
    original = {key: '[{"date": "2026-01-01"}]' for key in ('stats_obd_data', 'stats_rev_data', 'stats_obp_data')}
    ctx = original.copy()
    filter_statistics_range(RequestFactory().get('/', {'chart_range': 'custom', **dates}), ctx)
    assert ctx['chart_range_error']
    assert all(ctx[key] == '[]' for key in original)
    ctx = original.copy()
    filter_statistics_range(RequestFactory().get('/', {'chart_range': 'all'}), ctx)
    assert all(ctx[key] == value for key, value in original.items())


@pytest.mark.django_db
def test_failed_payment_warning_links_to_unresolved_orders(organizer_client, event, team):
    with scope(organizer=event.organizer, event=event):

        def create_order(status=Order.STATUS_PENDING):
            return event.orders.create(status=status, expires=now(), total=20)

        failed = create_order()
        failed.payments.create(state=OrderPayment.PAYMENT_STATE_FAILED, amount=20, provider='manual')
        resolved = create_order()
        resolved.payments.create(state=OrderPayment.PAYMENT_STATE_FAILED, amount=20, provider='manual')
        resolved.payments.create(state=OrderPayment.PAYMENT_STATE_CONFIRMED, amount=20, provider='manual')
        paid = create_order(Order.STATUS_PAID)
        paid.payments.create(state=OrderPayment.PAYMENT_STATE_FAILED, amount=20, provider='manual')
        create_order()
        unrelated_event = event.organizer.events.create(name='Other event', slug='other-event', date_from=now())
        unrelated = unrelated_event.orders.create(status=Order.STATUS_PENDING, expires=now(), total=20)
        unrelated.payments.create(state=OrderPayment.PAYMENT_STATE_FAILED, amount=20, provider='manual')
    response = organizer_client.get(dashboard_url(event))
    assert response.status_code == 200
    action = next(card for card in response.context['dashboard_actions'] if card['title'] == 'Failed payments')
    assert action['severity'] == 'danger'
    result = organizer_client.get(action['url'])
    assert result.status_code == 200
    assert [order.pk for order in result.context['orders']] == [failed.pk]
    with scope(organizer=event.organizer, event=event):
        failed.payments.create(state=OrderPayment.PAYMENT_STATE_CONFIRMED, amount=20, provider='manual')
    response = organizer_client.get(dashboard_url(event))
    assert not response.context['has_failed_payments']
    team.can_view_orders = False
    team.can_change_orders = False
    team.save(update_fields=['can_view_orders', 'can_change_orders'])
    assert not organizer_client.get(dashboard_url(event)).context['has_failed_payments']


@pytest.mark.django_db
def test_low_capacity_warning_excludes_unlimited_closed_and_sold_out(organizer_client, event):
    with scope(organizer=event.organizer, event=event):
        product = event.products.create(name='Limited admission', admission=True, default_price=20)
        quota = event.quotas.create(name='Low', size=10)
        quota.products.add(product)
        unlimited = event.quotas.create(name='Unlimited', size=None)
        unlimited.products.add(product)
        sold_out = event.quotas.create(name='Sold out', size=9)
        sold_out.products.add(product)
        closed = event.quotas.create(name='Closed', size=10, closed=True)
        closed.products.add(product)
        enough = event.quotas.create(name='Enough', size=12)
        enough.products.add(product)
        paid = event.orders.create(status=Order.STATUS_PAID, expires=now(), total=180)
        for _ in range(9):
            OrderPosition.objects.create(order=paid, product=product, price=20)
    response = organizer_client.get(dashboard_url(event))
    assert response.status_code == 200
    rows = {row['name']: row for row in response.context['ticket_dashboard']['sales_rows']}
    assert rows['Low']['remaining'] == 1
    assert rows['Low']['severity'] == 'warning'
    assert rows['Low']['status'] == 'Limited'
    assert [name for name, row in rows.items() if row['low_capacity']] == ['Low']
    actions = {str(card['title']): card for card in response.context['dashboard_actions']}
    assert 'Low-capacity quotas' in actions
    assert 'Sold-out quotas' in actions
    assert actions['Low-capacity quotas']['url'].endswith('/quotas/')


@pytest.mark.django_db
def test_dashboard_warns_when_pending_orders_exhaust_quota(organizer_client, event):
    with scope(organizer=event.organizer, event=event):
        paid = event.orders.create(status=Order.STATUS_PAID, expires=now(), total=20)
        pending = event.orders.create(status=Order.STATUS_PENDING, expires=now(), total=20)

        def make_quota(name, size=2, *, closed=False, active=True, release_after_exit=False):
            product = event.products.create(name=name, default_price=20, active=active)
            quota = event.quotas.create(name=name, size=size, closed=closed, release_after_exit=release_after_exit)
            quota.products.add(product)
            return product

        mixed = make_quota('Mixed orders')
        OrderPosition.objects.create(order=paid, product=mixed, price=20)
        OrderPosition.objects.create(order=pending, product=mixed, price=20)
        only_pending = make_quota('Pending only', size=1)
        OrderPosition.objects.create(order=pending, product=only_pending, price=20)
        closed = make_quota('Closed', size=1, closed=True)
        OrderPosition.objects.create(order=pending, product=closed, price=20)
        disabled = make_quota('Disabled', size=1, active=False)
        OrderPosition.objects.create(order=pending, product=disabled, price=20)
        sold_out = make_quota('Sold out', size=1)
        OrderPosition.objects.create(order=paid, product=sold_out, price=20)
        cart = make_quota('Cart hold', size=1)
        CartPosition.objects.create(event=event, product=cart, price=20, expires=now() + datetime.timedelta(minutes=10))
        waitlisted = make_quota('Waiting list hold', size=2)
        OrderPosition.objects.create(order=pending, product=waitlisted, price=20)
        WaitingListEntry.objects.create(event=event, product=waitlisted, email='wait@example.test')
        released = make_quota('Released by exit', release_after_exit=True)
        exited_position = OrderPosition.objects.create(order=paid, product=released, price=20)
        OrderPosition.objects.create(order=pending, product=released, price=20)
        WaitingListEntry.objects.create(event=event, product=released, email='other@example.test')
        checkin_list = event.checkin_lists.create(name='Entry/exit', allow_entry_after_exit=False)
        Checkin.objects.create(
            position=exited_position, list=checkin_list, datetime=now() - datetime.timedelta(minutes=1)
        )
        Checkin.objects.create(position=exited_position, list=checkin_list, type=Checkin.TYPE_EXIT, datetime=now())

    response = organizer_client.get(dashboard_url(event))
    assert response.status_code == 200
    rows = {row['name']: row for row in response.context['ticket_dashboard']['sales_rows']}
    assert rows['Mixed orders']['remaining'] == rows['Pending only']['remaining'] == 0
    assert rows['Mixed orders']['status'] == rows['Pending only']['status'] == 'Reserved by orders'
    assert rows['Cart hold']['status'] == 'Reserved'
    assert rows['Waiting list hold']['status'] == 'Reserved by orders'
    assert rows['Released by exit']['status'] == 'Reserved by orders'
    actions = {str(card['title']): card for card in response.context['dashboard_actions']}
    action = actions['Quotas exhausted by pending orders']
    assert action['severity'] == 'warning'
    assert str(action['description']) == '2 quotas have no remaining capacity with pending orders.'
    assert action['url'].endswith('/quotas/')
    assert 'Sold-out quotas' in actions
    assert 'Low-capacity quotas' not in actions
    assert [name for name, row in rows.items() if row['orders_exhausted']] == ['Mixed orders', 'Pending only']


@pytest.mark.django_db
def test_existing_plugin_receiver_signatures_work(organizer_client, event):
    def widget_receiver(signal, sender, subevent, lazy, request):
        return [{'content': 'Legacy receiver widget', 'display_size': 'small', 'lazy': 'legacy-widget'}]

    def top_receiver(signal, sender, request):
        return 'Legacy top extension'

    widget_receiver.__module__ = top_receiver.__module__ = 'eventyay.control.views.dashboards'
    event_dashboard_widgets.connect(widget_receiver, weak=False)
    event_dashboard_top.connect(top_receiver, weak=False)
    try:
        response = organizer_client.get(dashboard_url(event))
        assert response.status_code == 200
        assert b'data-lazy-id="legacy-widget"' in response.content
        assert b'Legacy top extension' in response.content
        lazy = organizer_client.get(dashboard_url(event) + 'widgets.json', {'dashboard': 'tickets'})
        assert lazy.status_code == 200
        assert any(w['content'] == 'Legacy receiver widget' for w in lazy.json()['widgets'])
    finally:
        event_dashboard_widgets.disconnect(widget_receiver)
        event_dashboard_top.disconnect(top_receiver)


@pytest.mark.django_db
def test_checkin_counts_batch_without_per_list_queries(event, ticket_sales):
    with scope(organizer=event.organizer, event=event):
        for index in range(10):
            event.checkin_lists.create(name=f'Additional list {index}')
        event.checkin_lists.create(name='Empty list', all_products=False)
        with CaptureQueriesContext(connection) as queries:
            rows, totals = _checkin_rows(event, None)
        assert len(queries) <= 5
        assert len(rows) == 13
        assert totals == {'checked_in': 1, 'total': 3, 'percent': 33.3}
        by_name = {row['name']: row for row in rows}
        assert by_name['Empty list']['total'] == 0
        assert by_name['Empty list']['checked_in'] == 0
        for row in by_name.values():
            cl = event.checkin_lists.get(name=row['name'])
            assert row['total'] == cl.positions.count()
            assert row['checked_in'] == cl.positions_inside.count()


@pytest.mark.django_db
def test_read_only_dashboard_does_not_close_quota(organizer_client, event):
    with scope(organizer=event.organizer, event=event):
        product = event.products.create(name='Ticket', default_price=20)
        quota = event.quotas.create(name='Auto-close quota', size=1, close_when_sold_out=True)
        quota.products.add(product)
        order = event.orders.create(status=Order.STATUS_PAID, expires=now(), total=20)
        OrderPosition.objects.create(order=order, product=product, price=20)
        quota.refresh_from_db()
        assert not quota.closed
    response = organizer_client.get(dashboard_url(event))
    assert response.status_code == 200
    quota.refresh_from_db()
    assert not quota.closed
    assert response.context['ticket_dashboard']['sales_rows'][0]['remaining'] == 0


@pytest.mark.django_db
@pytest.mark.parametrize('redis_backend', ['fake', 'live'])
def test_dashboard_read_only_quota_cache_does_not_prevent_closure(organizer_client, event, settings, redis_backend):
    redis_url = os.environ.get('TEST_REDIS_URL') if redis_backend == 'live' else None
    if redis_backend == 'live' and not redis_url:
        pytest.skip('TEST_REDIS_URL not set')
    redis_config = {
        'BACKEND': 'django_redis.cache.RedisCache',
        'LOCATION': redis_url or f'redis://dashboard-quota-{uuid.uuid4().hex}:6379/0',
    }
    if redis_backend == 'fake':
        redis_config['OPTIONS'] = {
            'CONNECTION_POOL_KWARGS': {
                'connection_class': fakeredis.FakeRedisConnection,
                'server': fakeredis.FakeServer(),
            },
        }
    settings.CACHES = {**settings.CACHES, 'redis': redis_config}
    settings.HAS_REDIS = True
    with scope(organizer=event.organizer, event=event):
        product = event.products.create(name='Ticket', default_price=20)
        quota = event.quotas.create(name='Auto-close quota', size=1, close_when_sold_out=True)
        quota.products.add(product)
        order = event.orders.create(status=Order.STATUS_PAID, expires=now(), total=20)
        OrderPosition.objects.create(order=order, product=product, price=20)

    rc = get_redis_connection('redis')
    cache_key = f'quotas:{event.pk}:availabilitycache'
    write_lock = f'quotas:availabilitycachewrite:{quota.pk}'
    try:
        response = organizer_client.get(dashboard_url(event))
        assert response.status_code == 200
        assert response.context['ticket_dashboard']['sales_rows'][0]['remaining'] == 0
        with scope(organizer=event.organizer, event=event):
            quota.refresh_from_db()
            assert not quota.closed
            cached_before = rc.hget(cache_key, str(quota.pk))
            lock_before = rc.exists(write_lock)
            assert quota.availability(allow_cache=True) == (Quota.AVAILABILITY_GONE, 0)
            quota.refresh_from_db()
            assert quota.closed
            assert cached_before is None
            assert not lock_before
            assert rc.hget(cache_key, str(quota.pk)) is not None
    finally:
        rc.hdel(cache_key, str(quota.pk))
        rc.delete(write_lock)


@pytest.mark.django_db
def test_dashboard_excludes_canceled_positions_and_keeps_date_scope(organizer_client, event):
    with scope(organizer=event.organizer, event=event):
        event.has_subevents = True
        event.save(update_fields=['has_subevents'])
        product = event.products.create(name='Ticket', admission=True, default_price=20)
        selected = event.subevents.create(name='Selected date', date_from=event.date_from)
        other = event.subevents.create(name='Other date', date_from=event.date_to)
        order = event.orders.create(status=Order.STATUS_PAID, expires=now(), total=20)
        OrderPosition.objects.create(order=order, product=product, subevent=selected, price=20)
        OrderPosition.objects.create(order=order, product=product, subevent=selected, price=20, canceled=True)
        OrderPosition.objects.create(order=order, product=product, subevent=other, price=20)
        event.quotas.create(name='Global quota', size=10).products.add(product)
        selected_quota = event.quotas.create(name='Selected quota', size=10, subevent=selected)
        selected_quota.products.add(product)
        event.checkin_lists.create(name='Global list')
        event.checkin_lists.create(name='Selected list', subevent=selected)
    response = organizer_client.get(dashboard_url(event), {'subevent': selected.pk})
    summary = response.context['ticket_dashboard']
    assert summary['attendees'] == {'ordered': 1, 'paid': 1}
    assert summary['revenue'] == 20
    assert [row['name'] for row in summary['sales_rows']] == ['Selected quota']
    assert [row['name'] for row in summary['checkin_rows']] == ['Selected list']
    row = summary['checkin_rows'][0]
    assert row['total'] == 1
    soup = BeautifulSoup(response.content, 'html.parser')
    assert soup.select_one(f'a[href="{row["present_url"]}"]')
    assert summary['checkin_link'].endswith(f'?subevent={selected.pk}')
    assert summary['quotas_link'].endswith(f'?subevent={selected.pk}')


@pytest.mark.django_db
def test_dashboard_warning_counts_match_order_filters_and_permissions(organizer_client, event, team):
    with scope(organizer=event.organizer, event=event):

        def make_order(status=Order.STATUS_PAID, approval=False, price=20):
            return event.orders.create(status=status, expires=now(), total=price, require_approval=approval)

        def record_payment(order, amount):
            order.payments.create(state=OrderPayment.PAYMENT_STATE_CONFIRMED, amount=amount, provider='manual')

        paid = make_order()
        # Multiple successful payment attempts must still count as one order.
        record_payment(paid, 15)
        record_payment(paid, 15)
        canceled = make_order(Order.STATUS_CANCELED)
        record_payment(canceled, 20)
        exact = make_order()
        record_payment(exact, 20)
        approval_a = make_order(Order.STATUS_PENDING, approval=True)
        approval_b = make_order(Order.STATUS_PENDING, approval=True)
        make_order(Order.STATUS_PENDING)
        make_order(Order.STATUS_EXPIRED, approval=True)
        other = event.organizer.events.create(name='Other event', slug='other-alert-event', date_from=now())
        other_pending = other.orders.create(status=Order.STATUS_PENDING, expires=now(), total=20, require_approval=True)
        record_payment(other_pending, 30)

    response = organizer_client.get(dashboard_url(event))
    assert response.status_code == 200
    assert response.context['overpaid_order_count'] == 2
    assert response.context['pending_approval_count'] == 2
    cards = {card['url'].split('status=')[-1]: card for card in response.context['dashboard_actions']}
    assert str(cards['overpaid']['description']).startswith('2 orders are overpaid.')
    assert str(cards['pa']['description']) == '2 orders are awaiting your approval.'
    for status, expected in (
        ('overpaid', {paid.pk, canceled.pk}),
        ('pa', {approval_a.pk, approval_b.pk}),
    ):
        orders = organizer_client.get(cards[status]['url'])
        assert orders.status_code == 200
        assert {order.pk for order in orders.context['orders']} == expected
    soup = BeautifulSoup(response.content, 'html.parser')
    assert '2 orders are overpaid.' in soup.select_one('a[href$="?status=overpaid"]').parent.get_text()
    assert '2 orders are awaiting your approval.' in soup.select_one('a[href$="?status=pa"]').parent.get_text()

    team.can_view_orders = False
    team.can_change_orders = False
    team.save(update_fields=['can_view_orders', 'can_change_orders'])
    hidden = organizer_client.get(dashboard_url(event))
    assert hidden.status_code == 200
    assert hidden.context['overpaid_order_count'] == 0
    assert hidden.context['pending_approval_count'] == 0
    assert not hidden.context['has_overpaid_orders']
    assert not hidden.context['has_pending_approvals']
    assert 'ticket_dashboard' not in hidden.context
    assert b'2 orders are overpaid.' not in hidden.content


@pytest.mark.django_db
def test_dashboard_distinct_order_counts_include_historical_canceled_positions(organizer_client, event):
    with scope(organizer=event.organizer, event=event):
        event.has_subevents = True
        event.save(update_fields=['has_subevents'])
        selected = event.subevents.create(name='Selected date', date_from=event.date_from)
        other = event.subevents.create(name='Other date', date_from=event.date_to)
        product = event.products.create(name='Admission', admission=True, default_price=20)

        def order_for(status, dates, canceled_positions=False):
            order = event.orders.create(status=status, expires=now(), total=20)
            for date in dates:
                OrderPosition.all.create(
                    order=order, product=product, subevent=date, price=20, canceled=canceled_positions
                )
            return order

        paid = order_for(Order.STATUS_PAID, [selected, selected, other])
        pending = order_for(Order.STATUS_PENDING, [selected, selected])
        canceled = order_for(Order.STATUS_CANCELED, [selected, selected, other], canceled_positions=True)
        order_for(Order.STATUS_CANCELED, [other], canceled_positions=True)
        # A paid order with only historical positions for the selected date
        # must not count as paid or canceled for that date.
        partially_canceled = order_for(Order.STATUS_PAID, [selected], canceled_positions=True)
        OrderPosition.objects.create(order=partially_canceled, product=product, subevent=other, price=20)
        order_for(Order.STATUS_PENDING, [other])
        order_for(Order.STATUS_EXPIRED, [selected])
        unrelated = event.organizer.events.create(name='Other event', slug='other-count-event', date_from=now())
        unrelated.orders.create(status=Order.STATUS_CANCELED, expires=now(), total=20)

    all_dates = organizer_client.get(dashboard_url(event))
    assert all_dates.status_code == 200
    assert all_dates.context['ticket_dashboard']['order_counts'] == {'paid': 2, 'pending': 2, 'canceled': 2}
    selected_response = organizer_client.get(dashboard_url(event), {'subevent': selected.pk})
    assert selected_response.status_code == 200
    summary = selected_response.context['ticket_dashboard']
    assert summary['order_counts'] == {'paid': 1, 'pending': 1, 'canceled': 1}
    assert summary['attendees'] == {'ordered': 4, 'paid': 2}
    soup = BeautifulSoup(selected_response.content, 'html.parser')
    for key, expected in (
        ('paid_link', {paid.pk}),
        ('pending_link', {pending.pk}),
        ('canceled_link', {canceled.pk}),
    ):
        link = summary[key]
        assert f'subevent={selected.pk}' in link
        assert any(a.get_text(strip=True) == '1' for a in soup.select(f'a[href="{link}"]'))
        orders = organizer_client.get(link)
        assert orders.status_code == 200
        assert {order.pk for order in orders.context['orders']} == expected


@pytest.mark.django_db
def test_pending_analytics_use_placement_date_and_current_status(organizer_client, event):
    placed = datetime.datetime(2026, 12, 10, 22, tzinfo=datetime.UTC)
    payment = placed + datetime.timedelta(days=2)
    with scope(organizer=event.organizer, event=event):
        event.settings.timezone = 'Asia/Kolkata'
        product = event.products.create(name='Ticket', admission=True, default_price=10)
        for status, amount in (
            (Order.STATUS_PENDING, 2),
            (Order.STATUS_PAID, 1),
            (Order.STATUS_EXPIRED, 1),
            (Order.STATUS_CANCELED, 1),
        ):
            order = event.orders.create(status=status, datetime=placed, expires=now(), total=10)
            for _ in range(amount):
                OrderPosition.objects.create(order=order, product=product, price=10)
            if status == Order.STATUS_PAID:
                OrderPayment.objects.create(
                    order=order,
                    amount=10,
                    provider='manual',
                    state=OrderPayment.PAYMENT_STATE_CONFIRMED,
                    payment_date=payment,
                )
    local_placed = placed.astimezone(ZoneInfo('Asia/Kolkata')).date().isoformat()
    local_payment = payment.astimezone(ZoneInfo('Asia/Kolkata')).date().isoformat()
    with timezone.override('Asia/Kolkata'):
        with CaptureQueriesContext(connection) as queries:
            response = organizer_client.get(dashboard_url(event), {'latest': '1'})
        assert response.status_code == 200
        count_queries = [
            query['sql']
            for query in queries
            if 'COUNT(' in query['sql']
            and 'GROUP BY' in query['sql']
            and '"base_orderposition"."product_id"' in query['sql']
        ]
        assert len(count_queries) == 1
        assert 'FILTER (WHERE' in count_queries[0]
        days = {row['date']: row for row in json.loads(response.context['stats_obd_data'])}
        assert days[local_placed]['pending'] == 1
        assert days[local_placed]['paid'] == 0
        assert days[local_payment]['paid'] == 1
        assert days[local_payment]['pending'] == 0
        assert json.loads(response.context['stats_obp_data'])[0]['pending'] == 2
        filtered = organizer_client.get(
            dashboard_url(event),
            {
                'chart_range': 'custom',
                'chart_from': local_placed,
                'chart_to': local_placed,
            },
        )
        assert json.loads(filtered.context['stats_obp_data'])[0]['pending'] == 2
        assert 'Pending orders' in filtered.content.decode()


@pytest.mark.django_db
def test_dashboard_quota_drilldown_matches_active_positions_and_permissions(organizer_client, event, team):
    with scope(organizer=event.organizer, event=event):
        event.has_subevents = True
        event.save(update_fields=['has_subevents'])
        first = event.subevents.create(name='First', date_from=event.date_from)
        second = event.subevents.create(name='Second', date_from=event.date_to)
        product = event.products.create(name='Plain', admission=True, default_price=10)
        other = event.products.create(name='Other', admission=True, default_price=10)
        variant = other.variations.create(value='Included', default_price=10)
        excluded = other.variations.create(value='Excluded', default_price=10)
        quota = event.quotas.create(name='Shared quota', size=10, subevent=first)
        second_quota = event.quotas.create(name='Shared quota', size=10, subevent=second)
        second_quota.products.add(product)
        quota.products.add(product)
        quota.variations.add(variant)

        def make_order(status, positions):
            order = event.orders.create(status=status, datetime=now(), expires=now(), total=10)
            for p, v, d in positions:
                OrderPosition.objects.create(order=order, product=p, variation=v, subevent=d, price=10)
            return order

        paid = make_order(Order.STATUS_PAID, [(product, None, first)])
        pending = make_order(Order.STATUS_PENDING, [(other, variant, first)])
        make_order(Order.STATUS_PAID, [(product, None, second), (other, excluded, first)])
        expired = make_order(Order.STATUS_EXPIRED, [(product, None, first)])
        canceled = make_order(Order.STATUS_CANCELED, [(product, None, first)])
        canceled.positions.update(canceled=True)
        second_paid = make_order(Order.STATUS_PAID, [(product, None, second)])
        global_quota = event.quotas.create(name='Global quota', size=10)
        global_quota.products.add(product)
        canceled_position_order = make_order(Order.STATUS_PAID, [(other, excluded, first)])
        OrderPosition.objects.create(
            order=canceled_position_order,
            product=product,
            subevent=first,
            price=10,
            canceled=True,
        )
        team.can_change_items = False
        team.save(update_fields=['can_change_items'])
    response = organizer_client.get(dashboard_url(event))
    row = next(
        row for row in response.context['ticket_dashboard']['sales_rows'] if row['ordered'] == 2 and row['pending'] == 1
    )
    assert row['ordered'] == 2
    assert row['paid'] == 1
    assert row['pending'] == 1
    soup = BeautifulSoup(response.content, 'html.parser')
    for link, expected in (
        ('ordered_url', {paid.pk, pending.pk}),
        ('paid_url', {paid.pk}),
        ('pending_url', {pending.pk}),
    ):
        assert soup.select_one(f'a[href="{row[link]}"]')
        result = organizer_client.get(row[link])
        assert result.status_code == 200
        assert {order.pk for order in result.context['orders']} == expected

    order_list_url = row['ordered_url'].split('?')[0]
    result = organizer_client.get(order_list_url, {'quota': quota.pk})
    assert result.status_code == 200
    assert {order.pk for order in result.context['orders']} == {paid.pk, pending.pk, expired.pk, canceled.pk}
    labels = {
        option['value']: option.get_text(strip=True)
        for option in BeautifulSoup(result.content, 'html.parser').select('select[name="quota"] option')
    }
    assert labels[str(global_quota.pk)] == 'Global quota'
    assert 'Shared quota' in labels[str(quota.pk)] and 'First' in labels[str(quota.pk)]
    assert 'Shared quota' in labels[str(second_quota.pk)] and 'Second' in labels[str(second_quota.pk)]
    assert labels[str(quota.pk)] != labels[str(second_quota.pk)]
    for status, expected in (
        ('p', {paid.pk}),
        ('n', {pending.pk}),
        ('np', {paid.pk, pending.pk}),
        ('e', {expired.pk}),
        ('ne', {pending.pk, expired.pk}),
        ('c', {canceled.pk}),
    ):
        result = organizer_client.get(order_list_url, {'quota': quota.pk, 'status': status})
        assert result.status_code == 200
        assert {order.pk for order in result.context['orders']} == expected
    result = organizer_client.get(order_list_url, {'quota': second_quota.pk, 'status': 'p'})
    assert result.status_code == 200
    assert second_paid.pk in {order.pk for order in result.context['orders']}
    assert paid.pk not in {order.pk for order in result.context['orders']}


@pytest.mark.django_db
def test_pending_analytics_refresh_on_denial_and_reactivation(client, event, user, team, settings):
    settings.CACHES = {
        **settings.CACHES,
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'ticket-pending-analytics-lifecycle',
        },
    }
    # CI stores sessions in the default cache. Authenticate after swapping
    # the backend so the dashboard requests use the session in the new cache.
    client.force_login(user)
    # The fixture's Event may have bound a DummyCache before this override.
    event = Event.objects.get(pk=event.pk)
    with scope(organizer=event.organizer, event=event):
        product = event.products.create(name='Ticket', admission=True, default_price=10)
        order = event.orders.create(
            status=Order.STATUS_PENDING,
            datetime=now(),
            expires=now(),
            total=10,
            require_approval=True,
        )
        OrderPosition.objects.create(order=order, product=product, price=10)

    def pending_counts():
        response = client.get(dashboard_url(event))
        assert response.status_code == 200
        return (
            sum(row['pending'] for row in json.loads(response.context['stats_obd_data'])),
            sum(row['pending'] for row in json.loads(response.context['stats_obp_data'])),
        )

    assert pending_counts() == (1, 1)
    with scope(organizer=event.organizer, event=event):
        assert event.cache.get('statistics_obd_data_v2_all') is not None
        assert event.cache.get('statistics_obp_data_v2_all') is not None
        deny_order(order, send_mail=False)
        assert event.cache.get('statistics_obd_data_v2_all') is None
        assert event.cache.get('statistics_obp_data_v2_all') is None
    assert pending_counts() == (0, 0)
    with scope(organizer=event.organizer, event=event):
        reactivate_order(order, force=True)
    assert pending_counts() == (1, 1)


@pytest.mark.django_db
def test_pending_analytics_refresh_on_expired_order_extension(client, event, user, team, settings):
    settings.CACHES = {
        **settings.CACHES,
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'ticket-pending-analytics-extension',
        },
    }
    client.force_login(user)
    event = Event.objects.get(pk=event.pk)
    with scope(organizer=event.organizer, event=event):
        event.has_subevents = True
        event.save(update_fields=['has_subevents'])
        first = event.subevents.create(name='First date', date_from=event.date_from)
        second = event.subevents.create(name='Second date', date_from=event.date_to)
        product = event.products.create(name='Admission', admission=True, default_price=10)

        def expired_order(date, capacity):
            quota = event.quotas.create(name=str(date.name), subevent=date, size=capacity)
            quota.products.add(product)
            order = event.orders.create(
                status=Order.STATUS_EXPIRED,
                datetime=now() - datetime.timedelta(days=2),
                expires=now() - datetime.timedelta(days=1),
                total=10,
            )
            OrderPosition.objects.create(order=order, product=product, subevent=date, price=10)
            return order

        expired = expired_order(first, 10)
        unavailable = expired_order(second, 0)

    def pending_counts(date=None):
        params = {'subevent': date.pk} if date else {}
        response = client.get(dashboard_url(event), params)
        assert response.status_code == 200
        return (
            sum(row['pending'] for row in json.loads(response.context['stats_obd_data'])),
            sum(row['pending'] for row in json.loads(response.context['stats_obp_data'])),
            response.context['ticket_dashboard']['order_counts']['pending'],
        )

    keys = [
        f'{chart}{suffix}'
        for chart in ('statistics_obd_data_v2_', 'statistics_obp_data_v2_')
        for suffix in ('all', first.pk, second.pk)
    ]
    for date in (None, first, second):
        assert pending_counts(date) == (0, 0, 0)
    with scope(organizer=event.organizer, event=event):
        assert all(event.cache.get(key) is not None for key in keys)
        # Rejected extensions must leave the order status and cache intact.
        with pytest.raises(OrderError):
            extend_order(expired, now() - datetime.timedelta(days=1))
        with pytest.raises(OrderError):
            extend_order(unavailable, now() + datetime.timedelta(days=1))
        assert all(event.cache.get(key) is not None for key in keys)
        expired.refresh_from_db()
        unavailable.refresh_from_db()
        assert expired.status == unavailable.status == Order.STATUS_EXPIRED
        extend_order(expired, now() + datetime.timedelta(days=1))
        expired.refresh_from_db()
        assert expired.status == Order.STATUS_PENDING
        assert all(event.cache.get(key) is None for key in keys)

    assert pending_counts() == (1, 1, 1)
    assert pending_counts(first) == (1, 1, 1)
    assert pending_counts(second) == (0, 0, 0)
    # Extending an already-pending order doesn't add another order.
    with scope(organizer=event.organizer, event=event):
        extend_order(expired, now() + datetime.timedelta(days=2))
    assert pending_counts() == (1, 1, 1)
    assert pending_counts(first) == (1, 1, 1)
    assert pending_counts(second) == (0, 0, 0)


@pytest.mark.django_db
def test_quota_status_distinguishes_product_and_variation_restrictions(organizer_client, event):
    with scope(organizer=event.organizer, event=event):
        event.has_subevents = True
        event.save(update_fields=['has_subevents'])
        date = event.subevents.create(name='Selected date', date_from=event.date_from)
        other_date = event.subevents.create(name='Other date', date_from=event.date_to)

        def quota_for(name, product=None, variation=None, subevent=date, size=10):
            quota = event.quotas.create(name=name, size=size, subevent=subevent)
            if product is not None:
                quota.products.add(product)
            if variation is not None:
                quota.products.add(variation.product)
                quota.variations.add(variation)
            return quota

        visible = event.products.create(name='Visible', default_price=10)
        inactive = event.products.create(name='Inactive', active=False, default_price=10)
        future = event.products.create(
            name='Future', available_from=now() + datetime.timedelta(days=1), default_price=10
        )
        past = event.products.create(name='Past', available_until=now() - datetime.timedelta(days=1), default_price=10)
        hidden = event.products.create(name='Hidden ticket', hide_without_voucher=True, default_price=10)
        quota_for('Disabled', product=inactive)
        quota_for('Future', product=future)
        quota_for('Past', product=past)
        quota_for('Hidden', product=hidden)
        quota_for('Other date', product=visible, subevent=other_date)
        quota_for('Date disabled', product=visible)
        SubEventProduct.objects.create(subevent=date, product=visible, disabled=True)
        public = event.products.create(name='Public', default_price=10)
        mixed = quota_for('Mixed', product=public)
        mixed.products.add(inactive)
        product = event.products.create(name='Variant ticket', default_price=10)
        disabled_variation = product.variations.create(value='Inactive variation', active=False)
        date_disabled_variant = product.variations.create(value='Date disabled variation')
        quota_for('Variant disabled', variation=disabled_variation)
        mixed_variant = quota_for('Mixed variant', variation=disabled_variation)
        mixed_variant.products.add(public)
        quota_for('Variant date disabled', variation=date_disabled_variant)
        SubEventProductVariation.objects.create(subevent=date, variation=date_disabled_variant, disabled=True)
        # A future variation may already be on sale after the preceding one
        # sells out. Reporting must not auto-close that preceding quota.
        staged = event.products.create(name='Staged', default_price=10, start_next_variation_on_sellout=True)
        first = staged.variations.create(value='First', position=1)
        opened = staged.variations.create(value='Next', position=2, available_from=now() + datetime.timedelta(days=1))
        first_quota = quota_for('First tier', variation=first, size=0)
        first_quota.close_when_sold_out = True
        first_quota.save(update_fields=['close_when_sold_out'])
        quota_for('Next tier', variation=opened)

    response = organizer_client.get(dashboard_url(event), {'subevent': date.pk})
    assert response.status_code == 200
    rows = {row['name']: row for row in response.context['ticket_dashboard']['sales_rows']}
    for name, status in (
        ('Disabled', 'Disabled'),
        ('Future', 'Unavailable'),
        ('Past', 'Unavailable'),
        ('Hidden', 'Hidden'),
        ('Date disabled', 'Disabled'),
        ('Variant disabled', 'Disabled'),
        ('Variant date disabled', 'Disabled'),
        ('Mixed variant', 'Available'),
        ('Mixed', 'Available'),
        ('Next tier', 'Available'),
    ):
        assert rows[name]['status'] == status
    assert rows['Disabled']['remaining'] == 10
    assert rows['Disabled']['severity'] == rows['Future']['severity'] == rows['Hidden']['severity'] == 'default'
    assert {member['name']: member['status'] for member in rows['Mixed']['products']} == {
        'Inactive': 'Disabled',
        'Public': None,
    }
    assert len(rows['Variant disabled']['products']) == 1
    assert {member['name']: member['status'] for member in rows['Mixed variant']['products']} == {
        'Variant ticket – Inactive variation': 'Disabled',
        'Public': None,
    }
    first_quota.refresh_from_db()
    assert not first_quota.closed
    soup = BeautifulSoup(response.content, 'html.parser')
    mixed_row = next(
        row for row in soup.select('.td-activity-table tr') if row.find('th', scope='row') and 'Mixed' in row.get_text()
    )
    assert mixed_row.select_one('.label-default').get_text(strip=True) == 'Disabled'
    other_response = organizer_client.get(dashboard_url(event), {'subevent': other_date.pk})
    assert other_response.context['ticket_dashboard']['sales_rows'][0]['status'] == 'Available'


@pytest.mark.django_db
def test_staged_quota_status_queries_do_not_scale_across_dates(organizer_client, event):
    with scope(organizer=event.organizer, event=event):
        event.has_subevents = True
        event.save(update_fields=['has_subevents'])
        product = event.products.create(name='Staged ticket', default_price=10, start_next_variation_on_sellout=True)
        first = product.variations.create(value='First', position=1)
        product.variations.create(value='Inactive intermediate', position=1, active=False)
        future = product.variations.create(
            value='Future', position=1, available_from=now() + datetime.timedelta(days=1)
        )

        def add_date(name, predecessor_capacity):
            date = event.subevents.create(name=name, date_from=event.date_from)
            predecessor = None
            if predecessor_capacity is not None:
                predecessor = event.quotas.create(
                    name=f'{name} first tier', subevent=date, size=predecessor_capacity, close_when_sold_out=True
                )
                predecessor.products.add(product)
                predecessor.variations.add(first)
            next_quota = event.quotas.create(name=f'{name} next tier', subevent=date, size=10)
            next_quota.products.add(product)
            next_quota.variations.add(future)
            return date, predecessor

        _sold_date, sold_quota = add_date('Sold out', 0)
        with CaptureQueriesContext(connection) as single_date_queries:
            rows, _ = _quota_rows(event, None)
        assert {row['name']: row['status'] for row in rows}['Sold out next tier'] == 'Available'

        add_date('Still selling', 5)
        reserved_date, _reserved_quota = add_date('Cart reserved', 1)
        CartPosition.objects.create(
            event=event,
            cart_id='staged-reserved-cart',
            subevent=reserved_date,
            product=product,
            variation=first,
            price=10,
            expires=now() + datetime.timedelta(hours=1),
        )
        add_date('No predecessor quota', None)
        with CaptureQueriesContext(connection) as multiple_date_queries:
            rows, _ = _quota_rows(event, None)
        assert len(multiple_date_queries) <= len(single_date_queries)
        statuses = {row['name']: row['status'] for row in rows}
        assert statuses['Sold out next tier'] == 'Available'
        assert statuses['Still selling next tier'] == 'Unavailable'
        assert statuses['Cart reserved next tier'] == 'Unavailable'
        assert statuses['No predecessor quota next tier'] == 'Available'
        sold_quota.refresh_from_db()
        assert not sold_quota.closed

    response = organizer_client.get(dashboard_url(event))
    assert response.status_code == 200
    assert {row['name']: row['status'] for row in response.context['ticket_dashboard']['sales_rows']} == statuses


@pytest.mark.django_db
def test_hidden_quota_dependencies_do_not_scale_event_queries_on_selected_date(organizer_client, event):
    with scope(organizer=event.organizer, event=event):
        event.has_subevents = True
        event.save(update_fields=['has_subevents'])
        selected = event.subevents.create(name='Selected', date_from=event.date_from)
        other = event.subevents.create(name='Other', date_from=event.date_from)
        main_quota = event.quotas.create(name='Selected quota', subevent=selected, size=10)

        def add_member(name, capacity, with_variation=False):
            dependency = event.quotas.create(name=f'{name} dependency', subevent=other, size=capacity)
            alternate = event.products.create(name=f'{name} alternate', default_price=10)
            dependency.products.add(alternate)
            product = event.products.create(name=name, default_price=10, hidden_if_available=dependency)
            main_quota.products.add(product)
            if with_variation:
                variation = product.variations.create(value='Morning')
                main_quota.variations.add(variation)

        add_member('Hidden direct', 10)
        add_member('Hidden variant', 10, with_variation=True)
        with CaptureQueriesContext(connection) as initial:
            rows, _ = _quota_rows(event, selected)
        assert len(rows) == 1
        assert rows[0]['status'] == 'Hidden'

        add_member('Visible direct', 0)
        add_member('Visible variant', 0, with_variation=True)
        with CaptureQueriesContext(connection) as expanded:
            rows, _ = _quota_rows(event, selected)
        # Availability must not perform a separate event lookup for each
        # dependency on an unselected date.
        assert len(expanded) <= len(initial)
        assert len(rows) == 1
        assert rows[0]['status'] == 'Available'
        statuses = {item['name']: item['status'] for item in rows[0]['products']}
        assert statuses == {
            'Hidden direct': 'Hidden',
            'Hidden variant – Morning': 'Hidden',
            'Visible direct': None,
            'Visible variant – Morning': None,
        }

    response = organizer_client.get(dashboard_url(event), {'subevent': selected.pk})
    assert response.status_code == 200
    dashboard_rows = response.context['ticket_dashboard']['sales_rows']
    assert len(dashboard_rows) == 1
    assert {item['name']: item['status'] for item in dashboard_rows[0]['products']} == statuses


@pytest.mark.django_db
def test_filtered_product_chart_reads_names_and_counts_from_same_snapshot(event):
    placed = datetime.datetime(2026, 12, 10, 12, tzinfo=datetime.UTC)
    with scope(organizer=event.organizer, event=event):
        order = event.orders.create(status=Order.STATUS_PAID, datetime=placed, expires=now(), total=20)
        first_product = event.products.create(name={'en': 'Admission', 'de': 'Eintritt'}, default_price=10)
        OrderPosition.objects.create(order=order, product=first_product, price=10)
        concurrent_inserted = False

        def insert_before_count(execute, sql, params, many, context):
            nonlocal concurrent_inserted
            if not concurrent_inserted and 'COUNT(' in sql and 'GROUP BY' in sql and '"base_orderposition"' in sql:
                # Simulate a product and its first position becoming visible
                # just before the aggregate SQL statement takes its snapshot.
                concurrent_inserted = True
                product = event.products.create(
                    name={'en': 'Admission', 'de': 'Eintritt'},
                    internal_name='New internal name',
                    default_price=10,
                )
                OrderPosition.objects.create(order=order, product=product, price=10)
            return execute(sql, params, many, context)

        request = RequestFactory().get(
            '/', {'chart_range': 'custom', 'chart_from': '2026-12-10', 'chart_to': '2026-12-10'}
        )
        request.event = event
        context = {'stats_obp_data': '[]', 'stats_obd_data': '[]', 'stats_rev_data': '[]'}
        with translation.override('de'), timezone.override('UTC'), connection.execute_wrapper(insert_before_count):
            filter_statistics_range(request, context)

        assert concurrent_inserted
        rows = {
            row['item']: (row['ordered'], row['paid'], row['pending']) for row in json.loads(context['stats_obp_data'])
        }
        assert rows == {'Eintritt': (1, 1, 0), 'New internal name': (1, 1, 0)}


@pytest.mark.django_db
@pytest.mark.parametrize('via_refund', [False, True])
def test_pending_analytics_refresh_after_direct_transition(
    client, event, user, team, settings, django_capture_on_commit_callbacks, via_refund, allow_all_entitlements
):
    settings.CACHES = {
        **settings.CACHES,
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'ticket-pending-analytics-direct',
        },
    }
    client.force_login(user)
    event = Event.objects.get(pk=event.pk)
    with scope(organizer=event.organizer, event=event):
        token = team.tokens.create(name='Dashboard regression')
        event.has_subevents = True
        event.save(update_fields=['has_subevents'])
        first = event.subevents.create(name='First date', date_from=event.date_from)
        second = event.subevents.create(name='Second date', date_from=event.date_to)
        product = event.products.create(name='Admission', admission=True, default_price=10)
        order = event.orders.create(status=Order.STATUS_PAID, datetime=now(), expires=now(), total=10)
        OrderPosition.objects.create(order=order, product=product, subevent=first, price=10)
        if via_refund:
            payment = order.payments.create(provider='manual', amount=10, state=OrderPayment.PAYMENT_STATE_CONFIRMED)
            refund = payment.create_external_refund(amount=Decimal('5'))

    def pending_counts(date=None):
        response = client.get(dashboard_url(event), {'subevent': date.pk} if date else {})
        assert response.status_code == 200
        return (
            sum(row['pending'] for row in json.loads(response.context['stats_obd_data'])),
            sum(row['pending'] for row in json.loads(response.context['stats_obp_data'])),
            response.context['ticket_dashboard']['order_counts']['pending'],
        )

    keys = [
        f'{chart}{suffix}'
        for chart in ('statistics_obd_data_v2_', 'statistics_obp_data_v2_')
        for suffix in ('all', first.pk, second.pk)
    ]
    for date in (None, first, second):
        assert pending_counts(date) == (0, 0, 0)
    with scope(organizer=event.organizer, event=event):
        assert all(event.cache.get(key) is not None for key in keys)
        # A rollback must not invalidate any warmed cache.
        with django_capture_on_commit_callbacks(execute=True) as callbacks:
            with transaction.atomic():
                mark_order_pending(order)
                assert all(event.cache.get(key) is not None for key in keys)
                transaction.set_rollback(True)
        assert callbacks == []
        order.refresh_from_db()
        assert order.status == Order.STATUS_PAID
        assert all(event.cache.get(key) is not None for key in keys)

    api = APIClient()
    api.credentials(HTTP_AUTHORIZATION='Token ' + token.token)
    order_url = f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/{order.code}/'
    if via_refund:
        action_url = (
            f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/orders/'
            f'{order.pk}/refunds/{refund.local_id}/process/'
        )
    else:
        action_url = f'{order_url}mark_pending/'
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        response = api.post(action_url, {'mark_refunded': False}, format='json')
        assert response.status_code == 200, response.content
        assert all(event.cache.get(key) is not None for key in keys)
    assert callbacks
    assert all(event.cache.get(key) is None for key in keys)
    order.refresh_from_db()
    assert order.status == Order.STATUS_PENDING
    assert pending_counts() == (1, 1, 1)
    assert pending_counts(first) == (1, 1, 1)
    assert pending_counts(second) == (0, 0, 0)

    with scope(organizer=event.organizer, event=event):
        with django_capture_on_commit_callbacks(execute=True) as callbacks:
            mark_order_pending(order, reset_expires=True)
        assert callbacks == []
        assert all(event.cache.get(key) is not None for key in keys)
