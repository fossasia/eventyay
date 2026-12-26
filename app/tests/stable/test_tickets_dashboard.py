import datetime
import json
from decimal import Decimal

import pytest
from bs4 import BeautifulSoup
from django.test import RequestFactory
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Checkin, Order, OrderPosition, WaitingListEntry
from eventyay.control.signals import event_dashboard_widgets
from eventyay.control.ticket_dashboard import filter_statistics_range


@pytest.fixture(autouse=True)
def dashboard_site_url(settings):
    settings.SITE_URL = "https://testserver"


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
        assert b'Custom plugin dashboard widget' in response.content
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
    invalid = RequestFactory().get('/', {'chart_range': 'custom', 'chart_from': '2026-01-03', 'chart_to': '2026-01-02'})
    filter_statistics_range(invalid, ctx)
    assert ctx['chart_range_error']
