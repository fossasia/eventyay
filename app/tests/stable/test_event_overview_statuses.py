from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from bs4 import BeautifulSoup
from django.conf import settings
from django.db import connection
from django.test import Client, RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from django_redis import get_redis_connection
from django_scopes import scope

from eventyay.base.models import (
    CfP,
    Event,
    LogEntry,
    Order,
    OrderPosition,
    Organizer,
    Product,
    ProductBundle,
    ProductVariation,
    Quota,
    Schedule,
    SubEventProduct,
    SubEventProductVariation,
)
from eventyay.base.models.auth import StaffSession
from eventyay.base.models.event import (
    _subevent_sales_window_state,
    evaluate_ticket_availability_for_events,
)
from eventyay.base.services.cart import CartError, CartManager
from eventyay.base.services.quotas import QuotaAvailability
from eventyay.base.settings import GlobalSettingsObject
from eventyay.control.forms.filter import EventFilterForm
from eventyay.eventyay_common.utils import EventCreatedFor


def _event_row_text(html_bytes, event_name):
    soup = BeautifulSoup(html_bytes, 'html.parser')
    for tr in soup.select('tbody tr'):
        text = tr.get_text(' ', strip=True)
        if str(event_name) in text:
            return text
    raise AssertionError(f'Event row for {event_name!r} not found in tbody')


@pytest.mark.django_db
def test_overview_statuses_variation_windows_sellout_and_quota_intersection(organizer):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        event = Event.objects.create(
            organizer=organizer,
            name='Variation Edge',
            slug='variation-edge',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )
    with scope(organizer=organizer, event=event):
        # 1. Product-level quota intersection: open quota + closed quota -> not on sale
        prod = Product.objects.create(event=event, name='Intersected', default_price=Decimal('10.00'))
        q_open = Quota.objects.create(event=event, name='Open Q', size=10)
        q_closed = Quota.objects.create(event=event, name='Closed Q', size=10, closed=True)
        q_open.products.add(prod)
        q_closed.products.add(prod)
        assert [s['key'] for s in event.get_overview_statuses(now_dt)] == ['published']

        # 2. Individual ProductVariation sales window (future available_from without sellout override)
        q_open.products.clear()
        q_closed.products.clear()
        tiered = Product.objects.create(
            event=event,
            name='Tiered',
            default_price=Decimal('20.00'),
            start_next_variation_on_sellout=False,
        )
        v1 = ProductVariation.objects.create(
            product=tiered,
            value='Future Tier',
            active=True,
            available_from=now_dt + timedelta(hours=4),
        )
        q_open.variations.add(v1)
        assert [s['key'] for s in event.get_overview_statuses(now_dt)] == ['published']
        assert [s['key'] for s in event.get_overview_statuses(now_dt + timedelta(hours=5))] == ['published', 'on_sale']

        # 3. Early-opening-on-sellout: future v2 unlocks once v1 sells out
        tiered.start_next_variation_on_sellout = True
        tiered.save()
        v1.available_from = None
        v1.position = 1
        v1.save()
        v2 = ProductVariation.objects.create(
            product=tiered,
            value='Next Tier',
            active=True,
            position=2,
            available_from=now_dt + timedelta(days=2),
        )
        q_v1 = Quota.objects.create(event=event, name='V1 Q', size=1)
        q_v1.variations.add(v1)
        q_v2 = Quota.objects.create(event=event, name='V2 Q', size=5)
        q_v2.variations.add(v2)
        q_open.variations.clear()
        order = Order.objects.create(
            event=event,
            status=Order.STATUS_PAID,
            expires=now_dt + timedelta(days=1),
            total=20,
        )
        OrderPosition.objects.create(order=order, product=tiered, variation=v1, price=20)
        assert [s['key'] for s in event.get_overview_statuses(now_dt)] == ['published', 'on_sale']


@pytest.mark.django_db
def test_overview_statuses_duplicate_shared_quota_with_populated_cache(organizer):
    """Two eligible products sharing one quota with a cached availability entry must not crash."""
    now_dt = timezone.now()
    with scope(organizer=organizer):
        event = Event.objects.create(
            organizer=organizer,
            name='Shared Quota',
            slug='shared-quota',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )
    with scope(organizer=organizer, event=event):
        p1 = Product.objects.create(event=event, name='Pass A', default_price=Decimal('10.00'))
        p2 = Product.objects.create(event=event, name='Pass B', default_price=Decimal('15.00'))
        shared_q = Quota.objects.create(event=event, name='Shared', size=10)
        shared_q.products.add(p1, p2)

    class FakeRedis:
        def hmget(self, key, fields):
            ts = str(int(now_dt.timestamp()))
            return [f'100,10,{ts}'.encode() for _ in fields]

    with (
        override_settings(HAS_REDIS=True),
        patch('eventyay.base.services.quotas.get_redis_connection', return_value=FakeRedis()),
    ):
        annotated = Event.attach_overview_ticket_availability(
            Event.with_overview_status_annotations(Event.objects.filter(pk=event.pk), now_dt=now_dt),
            now_dt=now_dt,
        )[0]
        assert [s['key'] for s in annotated.get_overview_statuses(now_dt)] == ['published', 'on_sale']


@pytest.mark.django_db
def test_overview_statuses_series_subevents_disabled_inventory_and_now_dt(organizer):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        series = Event.objects.create(
            organizer=organizer,
            name='Series Edge',
            slug='series-edge',
            date_from=now_dt - timedelta(days=5),
            date_to=now_dt - timedelta(days=4),
            has_subevents=True,
            live=True,
            tickets_published=True,
        )
    with scope(organizer=organizer, event=series):
        prod = Product.objects.create(event=series, name='Series Pass', default_price=Decimal('15.00'))
        inactive_sub = series.subevents.create(
            name='Inactive Future',
            date_from=now_dt + timedelta(days=10),
            date_to=now_dt + timedelta(days=11),
            active=False,
        )
        q_inactive = Quota.objects.create(event=series, subevent=inactive_sub, name='Inactive Q', size=10)
        q_inactive.products.add(prod)

        # Inactive subevent inventory is excluded -> Published only
        assert [s['key'] for s in series.get_overview_statuses(now_dt)] == ['published']

        # Active ended subevent with inventory + active future subevent with NO inventory -> Presale over
        ended_sub = series.subevents.create(
            name='Active Ended',
            date_from=now_dt - timedelta(days=3),
            date_to=now_dt - timedelta(days=2),
            active=True,
        )
        series.subevents.create(
            name='Active Future Empty',
            date_from=now_dt + timedelta(days=8),
            date_to=now_dt + timedelta(days=9),
            active=True,
        )
        q_ended = Quota.objects.create(event=series, subevent=ended_sub, name='Ended Q', size=10)
        q_ended.products.add(prod)
        annotated = Event.attach_overview_ticket_availability(
            Event.with_overview_status_annotations(Event.objects.filter(pk=series.pk), now_dt=now_dt),
            now_dt=now_dt,
        )[0]
        assert [s['key'] for s in annotated.get_overview_statuses(now_dt)] == ['published', 'presale_over']

        # Active subevent with future presale_start -> Presale not started
        future_sub = series.subevents.create(
            name='Active Future Presale',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            presale_start=now_dt + timedelta(days=1),
            active=True,
        )
        q_future = Quota.objects.create(event=series, subevent=future_sub, name='Future Q', size=10)
        q_future.products.add(prod)
        assert [s['key'] for s in series.get_overview_statuses(now_dt)] == ['published', 'presale_not_started']

        # SubEventProduct.disabled=True on future_sub suppresses it, leaving ended_sub -> Presale over
        SubEventProduct.objects.create(subevent=future_sub, product=prod, disabled=True)
        assert [s['key'] for s in series.get_overview_statuses(now_dt)] == ['published', 'presale_over']

        # Enabled inventory on another date is NOT suppressed by disabled inventory on future_sub
        open_sub = series.subevents.create(
            name='Active Open',
            date_from=now_dt + timedelta(days=2),
            date_to=now_dt + timedelta(days=3),
            active=True,
        )
        q_open = Quota.objects.create(event=series, subevent=open_sub, name='Open Q', size=10)
        q_open.products.add(prod)
        assert [s['key'] for s in series.get_overview_statuses(now_dt)] == ['published', 'on_sale']

        # SubEventProductVariation.disabled=True on one date does not suppress another date
        var_prod = Product.objects.create(event=series, name='Var Series', default_price=Decimal('25.00'))
        var = ProductVariation.objects.create(product=var_prod, value='Standard', active=True)
        q_open.products.clear()
        q_ended.products.clear()
        q_future.products.clear()
        q_open.variations.add(var)
        SubEventProductVariation.objects.create(subevent=open_sub, variation=var, disabled=True)
        assert [s['key'] for s in series.get_overview_statuses(now_dt)] == ['published']

        open_sub_2 = series.subevents.create(
            name='Active Open 2',
            date_from=now_dt + timedelta(days=4),
            date_to=now_dt + timedelta(days=5),
            active=True,
        )
        q_open_2 = Quota.objects.create(event=series, subevent=open_sub_2, name='Open Q 2', size=10)
        q_open_2.variations.add(var)
        assert [s['key'] for s in series.get_overview_statuses(now_dt)] == ['published', 'on_sale']

        # CFP deadline respects supplied now_dt
        series.talks_published = True
        series.save()
        series.settings.set('create_for', 'all')
        cfp, _ = CfP.objects.update_or_create(event=series, defaults={'deadline': now_dt + timedelta(hours=2)})
        series.cfp = cfp
        assert 'cfp_open' in [s['key'] for s in series.get_overview_statuses(now_dt)]
        assert 'cfp_open' not in [s['key'] for s in series.get_overview_statuses(now_dt + timedelta(hours=3))]


@pytest.mark.django_db
def test_event_filter_form_supports_standardized_statuses(organizer, user, team):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        ev_on_sale = Event.objects.create(
            organizer=organizer,
            name='On Sale Event',
            slug='filter-on-sale',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )
        ev_cfp = Event.objects.create(
            organizer=organizer,
            name='CFP Event',
            slug='filter-cfp',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            talks_published=True,
        )
        Event.objects.create(
            organizer=organizer,
            name='Draft Event',
            slug='filter-draft',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=False,
        )
        ev_past_single = Event.objects.create(
            organizer=organizer,
            name='Past Event',
            slug='filter-past-event',
            date_from=now_dt - timedelta(days=5),
            date_to=now_dt - timedelta(days=4),
            has_subevents=False,
            live=True,
        )

    with scope(organizer=organizer, event=ev_on_sale):
        p = Product.objects.create(event=ev_on_sale, name='Ticket', default_price=Decimal('10.00'))
        q = Quota.objects.create(event=ev_on_sale, name='Main', size=10)
        q.products.add(p)

    with scope(organizer=organizer, event=ev_cfp):
        CfP.objects.update_or_create(event=ev_cfp, defaults={'deadline': now_dt + timedelta(days=2)})

    with scope(organizer=organizer, event=ev_past_single):
        pass

    rf = RequestFactory()
    base_qs = organizer.events.all()

    def _filtered_slugs(status_values):
        req = rf.get('/', {'status': status_values})
        req.user = user
        req.session = type('S', (), {'session_key': ''})()
        form = EventFilterForm(data=req.GET, request=req, organizer=organizer)
        assert form.is_valid(), form.errors
        return set(form.filter_qs(base_qs).values_list('slug', flat=True))

    assert _filtered_slugs(['on_sale']) == {'filter-on-sale'}
    assert _filtered_slugs(['cfp_open']) == {'filter-cfp'}
    assert _filtered_slugs(['on_sale', 'draft']) == {'filter-on-sale', 'filter-draft'}
    assert _filtered_slugs(['past']) == {'filter-past-event'}
    assert _filtered_slugs(['live']) == {'filter-on-sale', 'filter-cfp'}


def _status_filter_slugs(organizer, user, status_values):
    req = RequestFactory().get('/', {'status': status_values})
    req.user = user
    req.session = type('S', (), {'session_key': ''})()
    form = EventFilterForm(data=req.GET, request=req, organizer=organizer)
    assert form.is_valid(), form.errors
    return set(form.filter_qs(organizer.events.all()).values_list('slug', flat=True))


@pytest.mark.django_db
def test_draft_filter_matches_draft_badge_for_past_events(organizer, user):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        past_draft = Event.objects.create(
            organizer=organizer,
            name='Past Draft',
            slug='filter-past-draft',
            date_from=now_dt - timedelta(days=2),
            date_to=now_dt - timedelta(days=1),
            live=False,
        )

    assert [status['key'] for status in past_draft.get_overview_statuses(now_dt)] == ['draft']
    assert _status_filter_slugs(organizer, user, ['draft']) == {'filter-past-draft'}
    assert _status_filter_slugs(organizer, user, ['past']) == {'filter-past-draft'}


@pytest.mark.django_db
def test_ticket_availability_requires_room_for_minimum_order_quantity(organizer, user):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        event = Event.objects.create(
            organizer=organizer,
            name='Pairs Only',
            slug='filter-pairs-only',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )
    with scope(organizer=organizer, event=event):
        product = Product.objects.create(event=event, name='Pair', default_price=Decimal('10.00'), min_per_order=2)
        quota = Quota.objects.create(event=event, name='Main', size=1)
        quota.products.add(product)

    def badge_keys():
        event.refresh_from_db()
        return [status['key'] for status in event.get_overview_statuses(timezone.now())]

    assert 'on_sale' not in badge_keys()
    assert _status_filter_slugs(organizer, user, ['on_sale']) == set()

    with scope(organizer=organizer, event=event):
        quota.size = 2
        quota.save()
        if settings.HAS_REDIS:
            get_redis_connection('redis').hdel(f'quotas:{event.pk}:availabilitycache', str(quota.pk))
    assert 'on_sale' in badge_keys()
    assert _status_filter_slugs(organizer, user, ['on_sale']) == {'filter-pairs-only'}


@pytest.mark.django_db
def test_event_filter_form_on_sale_matches_badge_eligibility(organizer, user):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        ev_sold_out = Event.objects.create(
            organizer=organizer,
            name='Sold Out',
            slug='filter-sold-out',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )
        ev_disabled_prod = Event.objects.create(
            organizer=organizer,
            name='Disabled Prod Series',
            slug='filter-disabled-prod',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            has_subevents=True,
            live=True,
            tickets_published=True,
        )
        ev_disabled_var = Event.objects.create(
            organizer=organizer,
            name='Disabled Var Series',
            slug='filter-disabled-var',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            has_subevents=True,
            live=True,
            tickets_published=True,
        )
        ev_var_windows = Event.objects.create(
            organizer=organizer,
            name='Var Windows',
            slug='filter-var-windows',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )
        ev_available = Event.objects.create(
            organizer=organizer,
            name='Available',
            slug='filter-available',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )

    # 1. Sold-out event
    with scope(organizer=organizer, event=ev_sold_out):
        p_so = Product.objects.create(event=ev_sold_out, name='Ticket', default_price=Decimal('10.00'))
        q_so = Quota.objects.create(event=ev_sold_out, name='Q', size=1)
        q_so.products.add(p_so)
        o = Order.objects.create(
            event=ev_sold_out,
            status=Order.STATUS_PAID,
            expires=now_dt + timedelta(days=1),
            total=10,
        )
        OrderPosition.objects.create(order=o, product=p_so, price=10)

    # 2. Disabled product on subevent 1 only
    with scope(organizer=organizer, event=ev_disabled_prod):
        p_dp = Product.objects.create(event=ev_disabled_prod, name='Pass', default_price=Decimal('10.00'))
        se_dp1 = ev_disabled_prod.subevents.create(
            name='S1', date_from=now_dt + timedelta(days=5), date_to=now_dt + timedelta(days=6), active=True
        )
        q_dp1 = Quota.objects.create(event=ev_disabled_prod, subevent=se_dp1, name='Q1', size=5)
        q_dp1.products.add(p_dp)
        SubEventProduct.objects.create(subevent=se_dp1, product=p_dp, disabled=True)

    # 3. Disabled variation on subevent 1, enabled on subevent 2
    with scope(organizer=organizer, event=ev_disabled_var):
        p_dv = Product.objects.create(event=ev_disabled_var, name='VarPass', default_price=Decimal('10.00'))
        v_dv = ProductVariation.objects.create(product=p_dv, value='Std', active=True)
        se_dv1 = ev_disabled_var.subevents.create(
            name='S1', date_from=now_dt + timedelta(days=5), date_to=now_dt + timedelta(days=6), active=True
        )
        se_dv2 = ev_disabled_var.subevents.create(
            name='S2', date_from=now_dt + timedelta(days=7), date_to=now_dt + timedelta(days=8), active=True
        )
        q_dv1 = Quota.objects.create(event=ev_disabled_var, subevent=se_dv1, name='Q1', size=5)
        q_dv1.variations.add(v_dv)
        q_dv2 = Quota.objects.create(event=ev_disabled_var, subevent=se_dv2, name='Q2', size=5)
        q_dv2.variations.add(v_dv)
        SubEventProductVariation.objects.create(subevent=se_dv1, variation=v_dv, disabled=True)

    # 4. Future and expired variation windows
    with scope(organizer=organizer, event=ev_var_windows):
        p_vw = Product.objects.create(event=ev_var_windows, name='Tiered', default_price=Decimal('10.00'))
        v_future = ProductVariation.objects.create(
            product=p_vw, value='Future', active=True, available_from=now_dt + timedelta(days=1)
        )
        v_expired = ProductVariation.objects.create(
            product=p_vw, value='Expired', active=True, available_until=now_dt - timedelta(hours=1)
        )
        q_vw = Quota.objects.create(event=ev_var_windows, name='Q', size=10)
        q_vw.variations.add(v_future, v_expired)

    # 5. Genuinely available event
    with scope(organizer=organizer, event=ev_available):
        p_av = Product.objects.create(event=ev_available, name='Avail', default_price=Decimal('10.00'))
        q_av = Quota.objects.create(event=ev_available, name='Q', size=5)
        q_av.products.add(p_av)

    rf = RequestFactory()
    req = rf.get('/', {'status': ['on_sale']})
    req.user = user
    req.session = type('S', (), {'session_key': ''})()
    form = EventFilterForm(data=req.GET, request=req, organizer=organizer)
    assert form.is_valid(), form.errors
    slugs = set(form.filter_qs(organizer.events.all()).values_list('slug', flat=True))
    assert slugs == {'filter-disabled-var', 'filter-available'}

    # Adding an enabled second subevent to ev_disabled_prod makes it eligible too
    with scope(organizer=organizer, event=ev_disabled_prod):
        se_dp2 = ev_disabled_prod.subevents.create(
            name='S2', date_from=now_dt + timedelta(days=7), date_to=now_dt + timedelta(days=8), active=True
        )
        q_dp2 = Quota.objects.create(event=ev_disabled_prod, subevent=se_dp2, name='Q2', size=5)
        q_dp2.products.add(p_dp)
    slugs = set(form.filter_qs(organizer.events.all()).values_list('slug', flat=True))
    assert slugs == {'filter-disabled-prod', 'filter-disabled-var', 'filter-available'}


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL='https://testserver')
def test_overview_statuses_rendered_across_all_four_views(organizer_client, staff_user, organizer, event, team):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        event.live = True
        event.tickets_published = True
        event.talks_published = True
        event.date_from = now_dt + timedelta(days=5)
        event.date_to = now_dt + timedelta(days=6)
        event.save()
        team.can_view_orders = True
        team.save()

    with scope(organizer=organizer, event=event):
        event.settings.set('create_for', 'all')
        event.settings.set('show_schedule', True)
        event.settings.set('venueless_url', 'https://video.example.com/room')
        event.settings.set('venueless_issuer', 'issuer')
        event.settings.set('venueless_audience', 'audience')
        event.settings.set('venueless_secret', 'secret')
        event.settings.set('venueless_show_public_link', True)

        prod = Product.objects.create(event=event, name='Ticket', default_price=Decimal('10.00'))
        quota = Quota.objects.create(event=event, name='Main', size=5)
        quota.products.add(prod)
        CfP.objects.update_or_create(event=event, defaults={'deadline': now_dt + timedelta(days=2)})
        Schedule.objects.create(event=event, version='1.0', published=now_dt - timedelta(minutes=1))

    admin_client = Client()
    admin_client.force_login(staff_user)
    session = admin_client.session
    session.save()
    StaffSession.objects.create(user=staff_user, session_key=session.session_key, comment='test')

    urls = [
        reverse('eventyay_common:organizer.events', kwargs={'organizer': organizer.slug}),
        reverse('eventyay_common:events'),
        reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug}) + '?refresh=1',
        reverse('eventyay_admin:admin.events'),
    ]
    for idx, url in enumerate(urls):
        active_client = admin_client if idx == 3 else organizer_client
        response = active_client.get(url)
        assert response.status_code == 200
        row_text = _event_row_text(response.content, event.name)
        for label in (
            'Published',
            'Tickets on sale',
            'Call for proposals open',
            'Schedule published',
            'Online event available',
        ):
            assert label in row_text, f'Missing {label!r} in {url}'

    # Presale not started and Presale over transitions across all four views
    with scope(organizer=organizer):
        event.talks_published = False
        event.settings.set('venueless_show_public_link', False)
        event.presale_start = now_dt + timedelta(days=1)
        event.save()
    for idx, url in enumerate(urls):
        active_client = admin_client if idx == 3 else organizer_client
        response = active_client.get(url)
        assert response.status_code == 200
        row_text = _event_row_text(response.content, event.name)
        assert 'Published' in row_text
        assert 'Presale not started' in row_text
        assert 'Tickets on sale' not in row_text

    with scope(organizer=organizer):
        event.presale_start = None
        event.presale_end = now_dt - timedelta(hours=1)
        event.save()
    for idx, url in enumerate(urls):
        active_client = admin_client if idx == 3 else organizer_client
        response = active_client.get(url)
        assert response.status_code == 200
        row_text = _event_row_text(response.content, event.name)
        assert 'Published' in row_text
        assert 'Presale over' in row_text
        assert 'Tickets on sale' not in row_text

    # Draft event explicitly requested on My Events (?status=draft) and other overviews
    with scope(organizer=organizer):
        event.live = False
        event.save()
    for idx, url in enumerate(urls):
        active_client = admin_client if idx == 3 else organizer_client
        target_url = f'{url}&status=draft' if '?' in url else f'{url}?status=draft'
        response = active_client.get(target_url)
        assert response.status_code == 200
        row_text = _event_row_text(response.content, event.name)
        assert 'Draft' in row_text
        assert 'Published' not in row_text
        assert 'Tickets on sale' not in row_text


@pytest.mark.django_db
def test_event_filter_form_on_sale_matches_past_date_with_future_presale_and_same_day_event(organizer, user):
    tz = ZoneInfo('UTC')
    now_midday = timezone.now().astimezone(tz).replace(hour=12, minute=0, second=0, microsecond=0)
    earlier_today = now_midday - timedelta(hours=4)

    with scope(organizer=organizer):
        ev_past_date_future_presale = Event.objects.create(
            organizer=organizer,
            name='Future Presale After Date',
            slug='past-date-future-presale',
            date_from=now_midday - timedelta(days=2),
            date_to=now_midday - timedelta(days=1),
            presale_end=now_midday + timedelta(days=2),
            live=True,
            tickets_published=True,
        )
        ev_same_day = Event.objects.create(
            organizer=organizer,
            name='Same Day Event',
            slug='same-day-on-sale',
            date_from=earlier_today,
            date_to=None,
            presale_end=None,
            live=True,
            tickets_published=True,
        )
        # Event.save() normalizes date_to=None to date_from + 24 hours.
        assert ev_same_day.date_to == earlier_today + timedelta(hours=24)

    # Exercise the no-end same-day fallback directly with an unsaved in-memory Event.
    in_memory_same_day = Event(
        organizer=organizer,
        name='In Memory Same Day',
        slug='in-memory-same-day',
        date_from=earlier_today,
        date_to=None,
        presale_end=None,
        live=True,
        tickets_published=True,
    )
    in_memory_same_day.__dict__['timezone'] = tz
    with scope(organizer=organizer):
        assert _subevent_sales_window_state(in_memory_same_day, None, now_midday) == 'on_sale'
        assert _subevent_sales_window_state(in_memory_same_day, None, now_midday + timedelta(days=1)) == 'presale_over'

    for ev in (ev_past_date_future_presale, ev_same_day):
        with scope(organizer=organizer, event=ev):
            ev.settings.set('timezone', 'UTC')
            prod = Product.objects.create(event=ev, name='Ticket', default_price=Decimal('10.00'))
            quota = Quota.objects.create(event=ev, name='Main', size=5)
            quota.products.add(prod)
        assert any(badge['key'] == 'on_sale' for badge in ev.get_overview_statuses(now_dt=now_midday)), (
            f'Expected Tickets on sale badge for {ev.slug}'
        )

    rf = RequestFactory()
    req = rf.get('/', {'status': ['on_sale']})
    req.user = user
    req.session = type('S', (), {'session_key': ''})()
    form = EventFilterForm(data=req.GET, request=req, organizer=organizer)
    assert form.is_valid(), form.errors
    with patch('eventyay.control.forms.filter.now', return_value=now_midday):
        slugs = set(form.filter_qs(organizer.events.all()).values_list('slug', flat=True))
    assert slugs == {'past-date-future-presale', 'same-day-on-sale'}


@pytest.mark.django_db
def test_event_filter_form_narrows_candidates_before_on_sale_evaluation(organizer, staff_user):
    now_dt = timezone.now()
    other_organizer = Organizer.objects.create(name='Other Org', slug='other-org')
    with scope(organizer=organizer):
        ev_target = Event.objects.create(
            organizer=organizer,
            name='Target Summit',
            slug='target-summit',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )
        ev_other_name = Event.objects.create(
            organizer=organizer,
            name='Unrelated Conf',
            slug='unrelated-conf',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )
    with scope(organizer=other_organizer):
        ev_other_org = Event.objects.create(
            organizer=other_organizer,
            name='Target Other Org',
            slug='target-other-org',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )

    for org, ev in ((organizer, ev_target), (organizer, ev_other_name), (other_organizer, ev_other_org)):
        with scope(organizer=org, event=ev):
            prod = Product.objects.create(event=ev, name='Ticket', default_price=Decimal('10.00'))
            quota = Quota.objects.create(event=ev, name='Main', size=5)
            quota.products.add(prod)

    rf = RequestFactory()
    req = rf.get('/', {'status': ['on_sale'], 'organizer': str(organizer.pk), 'query': 'target'})
    req.user = staff_user
    req.session = type('S', (), {'session_key': 'staff-filter-test'})()
    StaffSession.objects.create(user=staff_user, session_key='staff-filter-test', comment='test')

    form = EventFilterForm(data=req.GET, request=req)
    assert form.is_valid(), form.errors

    seen_candidate_slugs = []

    def _recording_eval(events, now_dt=None):
        seen_candidate_slugs.extend(e.slug for e in events)
        return evaluate_ticket_availability_for_events(events, now_dt=now_dt)

    with patch('eventyay.control.forms.filter.evaluate_ticket_availability_for_events', side_effect=_recording_eval):
        result_slugs = set(form.filter_qs(Event.objects.all()).values_list('slug', flat=True))

    assert seen_candidate_slugs == ['target-summit']
    assert result_slugs == {'target-summit'}


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL='https://testserver')
def test_event_filter_form_component_presale_and_admin_list_filters(organizer, user, staff_user):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        ev_private_cfp = Event.objects.create(
            organizer=organizer,
            name='Private Talks CFP',
            slug='private-talks-cfp',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            talks_published=False,
            private_testmode=True,
        )
        ev_disabled_talks = Event.objects.create(
            organizer=organizer,
            name='Disabled Talks',
            slug='disabled-talks',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            talks_published=True,
        )
        ev_hidden_schedule = Event.objects.create(
            organizer=organizer,
            name='Hidden Schedule',
            slug='hidden-schedule',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            talks_published=True,
        )
        ev_visible_schedule = Event.objects.create(
            organizer=organizer,
            name='Visible Schedule',
            slug='visible-schedule',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            talks_published=True,
        )
        ev_incomplete_video = Event.objects.create(
            organizer=organizer,
            name='Incomplete Video',
            slug='incomplete-video',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
        )
        ev_valid_video = Event.objects.create(
            organizer=organizer,
            name='Valid Video',
            slug='valid-video',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
        )
        ev_presale_future = Event.objects.create(
            organizer=organizer,
            name='Presale Future',
            slug='presale-future',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            presale_start=now_dt + timedelta(days=1),
            live=True,
            tickets_published=True,
        )
        ev_presale_past = Event.objects.create(
            organizer=organizer,
            name='Presale Past',
            slug='presale-past',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            presale_end=now_dt - timedelta(hours=1),
            live=True,
            tickets_published=True,
        )
        ev_on_sale = Event.objects.create(
            organizer=organizer,
            name='On Sale Admin',
            slug='on-sale-admin',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )
        ev_past_draft_series = Event.objects.create(
            organizer=organizer,
            name='Past Draft Series',
            slug='past-draft-series',
            date_from=now_dt - timedelta(days=5),
            date_to=now_dt - timedelta(days=4),
            has_subevents=True,
            live=False,
        )

    with scope(organizer=organizer, event=ev_private_cfp):
        ev_private_cfp.settings.set('create_for', 'all')
        ev_private_cfp.settings.set('private_testmode_talks', True)
        CfP.objects.update_or_create(event=ev_private_cfp, defaults={'deadline': now_dt + timedelta(days=2)})

    with scope(organizer=organizer, event=ev_disabled_talks):
        ev_disabled_talks.settings.set('create_for', 'tickets')
        CfP.objects.update_or_create(event=ev_disabled_talks, defaults={'deadline': now_dt + timedelta(days=2)})

    with scope(organizer=organizer, event=ev_hidden_schedule):
        ev_hidden_schedule.settings.set('create_for', 'all')
        ev_hidden_schedule.feature_flags['show_schedule'] = False
        ev_hidden_schedule.save(update_fields=['feature_flags'])
        CfP.objects.update_or_create(event=ev_hidden_schedule, defaults={'deadline': now_dt - timedelta(days=1)})
        Schedule.objects.create(event=ev_hidden_schedule, version='1.0', published=now_dt - timedelta(minutes=1))

    with scope(organizer=organizer, event=ev_visible_schedule):
        ev_visible_schedule.settings.set('create_for', 'all')
        ev_visible_schedule.feature_flags['show_schedule'] = True
        ev_visible_schedule.save(update_fields=['feature_flags'])
        CfP.objects.update_or_create(event=ev_visible_schedule, defaults={'deadline': now_dt - timedelta(days=1)})
        Schedule.objects.create(event=ev_visible_schedule, version='1.0', published=now_dt - timedelta(minutes=1))

    with scope(organizer=organizer, event=ev_incomplete_video):
        ev_incomplete_video.settings.set('venueless_url', 'https://video.example.com/room')
        ev_incomplete_video.settings.set('venueless_show_public_link', True)

    with scope(organizer=organizer, event=ev_valid_video):
        ev_valid_video.settings.set('venueless_url', 'https://video.example.com/room')
        ev_valid_video.settings.set('venueless_issuer', 'issuer')
        ev_valid_video.settings.set('venueless_audience', 'audience')
        ev_valid_video.settings.set('venueless_secret', 'secret')
        ev_valid_video.settings.set('venueless_show_public_link', True)

    for ev in (ev_presale_future, ev_presale_past, ev_on_sale):
        with scope(organizer=organizer, event=ev):
            p = Product.objects.create(event=ev, name='Ticket', default_price=Decimal('10.00'))
            q = Quota.objects.create(event=ev, name='Main', size=5)
            q.products.add(p)

    with scope(organizer=organizer, event=ev_past_draft_series):
        ev_past_draft_series.subevents.create(
            name='Ended', date_from=now_dt - timedelta(days=5), date_to=now_dt - timedelta(days=4), active=True
        )

    rf = RequestFactory()

    def _filtered_slugs(status_list):
        req = rf.get('/', {'status': status_list})
        req.user = user
        req.session = type('S', (), {'session_key': ''})()
        form = EventFilterForm(data=req.GET, request=req, organizer=organizer)
        assert form.is_valid(), form.errors
        return set(form.filter_qs(organizer.events.all()).values_list('slug', flat=True))

    assert _filtered_slugs(['cfp_open']) == {'private-talks-cfp'}
    assert _filtered_slugs(['schedule_published']) == {'visible-schedule'}
    assert _filtered_slugs(['video_available']) == {'valid-video'}
    assert _filtered_slugs(['presale_not_started']) == {'presale-future'}
    assert _filtered_slugs(['presale_over']) == {'presale-past'}
    assert 'past-draft-series' in _filtered_slugs(['draft'])
    assert 'past-draft-series' not in _filtered_slugs(['past'])

    # AdminEventList preserves selected component/ticket status without My Events tab normalization
    admin_client = Client()
    admin_client.force_login(staff_user)
    session = admin_client.session
    session.save()
    StaffSession.objects.create(user=staff_user, session_key=session.session_key, comment='test')
    resp = admin_client.get(reverse('eventyay_admin:admin.events') + '?status=on_sale')
    assert resp.status_code == 200
    assert _event_row_text(resp.content, ev_on_sale.name)
    assert str(ev_presale_future.name) not in ''.join(
        t.get_text() for t in BeautifulSoup(resp.content, 'html.parser').select('tbody')
    )


@pytest.mark.django_db
def test_ticket_availability_sales_channels_series_quotas_bundles_and_now_dt(organizer, user):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        ev_no_web = Event.objects.create(
            organizer=organizer,
            name='No Web Channel',
            slug='no-web-channel',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
            sales_channels=['kiosk'],
        )
        ev_series_null_quota = Event.objects.create(
            organizer=organizer,
            name='Series Null Quota',
            slug='series-null-quota',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            has_subevents=True,
            live=True,
            tickets_published=True,
        )
        ev_bundle = Event.objects.create(
            organizer=organizer,
            name='Bundle Capacity',
            slug='bundle-capacity',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )
        ev_long_series = Event.objects.create(
            organizer=organizer,
            name='Long Series',
            slug='long-series',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=20),
            has_subevents=True,
            live=True,
            tickets_published=True,
        )
        ev_time_edge = Event.objects.create(
            organizer=organizer,
            name='Time Edge',
            slug='time-edge',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            presale_end=now_dt + timedelta(hours=1),
            live=True,
            tickets_published=True,
            talks_published=True,
        )

    with scope(organizer=organizer, event=ev_no_web):
        p = Product.objects.create(event=ev_no_web, name='Ticket', default_price=Decimal('10.00'))
        q = Quota.objects.create(event=ev_no_web, name='Q', size=5)
        q.products.add(p)
        assert [b['key'] for b in ev_no_web.get_overview_statuses(now_dt=now_dt)] == ['published']

    with scope(organizer=organizer, event=ev_series_null_quota):
        p = Product.objects.create(event=ev_series_null_quota, name='Ticket', default_price=Decimal('10.00'))
        ev_series_null_quota.subevents.create(
            name='D1', date_from=now_dt + timedelta(days=5), date_to=now_dt + timedelta(days=6), active=True
        )
        q_null = Quota.objects.create(event=ev_series_null_quota, subevent=None, name='CopiedNull', size=5)
        q_null.products.add(p)
        assert [b['key'] for b in ev_series_null_quota.get_overview_statuses(now_dt=now_dt)] == ['published']

    with scope(organizer=organizer, event=ev_bundle):
        p_main = Product.objects.create(event=ev_bundle, name='Main', default_price=Decimal('20.00'))
        p_addon = Product.objects.create(
            event=ev_bundle, name='Addon', default_price=Decimal('5.00'), require_bundling=True
        )
        q_main = Quota.objects.create(event=ev_bundle, name='QMain', size=5)
        q_main.products.add(p_main)
        q_main.rebuild_cache(now_dt=now_dt)
        q_addon = Quota.objects.create(event=ev_bundle, name='QAddon', size=1)
        q_addon.products.add(p_addon)
        q_addon.rebuild_cache(now_dt=now_dt)
        ProductBundle.objects.create(base_product=p_main, bundled_product=p_addon, count=2)
        assert [b['key'] for b in ev_bundle.get_overview_statuses(now_dt=now_dt)] == ['published']
        q_addon.size = 2
        q_addon.save()
        q_addon.rebuild_cache(now_dt=now_dt)
        assert 'on_sale' in [b['key'] for b in ev_bundle.get_overview_statuses(now_dt=now_dt)]

    with scope(organizer=organizer, event=ev_long_series):
        p_tier = Product.objects.create(
            event=ev_long_series,
            name='Tiered',
            default_price=Decimal('10.00'),
            start_next_variation_on_sellout=True,
        )
        v1 = ProductVariation.objects.create(
            product=p_tier, value='Early', position=1, active=True, available_until=now_dt - timedelta(hours=1)
        )
        v2 = ProductVariation.objects.create(
            product=p_tier, value='Next', position=2, active=True, available_from=now_dt + timedelta(days=1)
        )
        for i in range(10):
            se = ev_long_series.subevents.create(
                name=f'D{i}',
                date_from=now_dt + timedelta(days=5 + i),
                date_to=now_dt + timedelta(days=6 + i),
                active=True,
            )
            q1 = Quota.objects.create(event=ev_long_series, subevent=se, name=f'Q1-{i}', size=5)
            q1.variations.add(v1)
            q2 = Quota.objects.create(event=ev_long_series, subevent=se, name=f'Q2-{i}', size=5)
            q2.variations.add(v2)

    with CaptureQueriesContext(connection) as ctx:
        Event.attach_overview_ticket_availability([ev_long_series], now_dt=now_dt)
    assert ev_long_series._overview_ticket_state == ''
    assert len(ctx) <= 18

    with scope(organizer=organizer, event=ev_time_edge):
        ev_time_edge.settings.set('create_for', 'all')
        p_t = Product.objects.create(event=ev_time_edge, name='T', default_price=Decimal('10.00'))
        q_t = Quota.objects.create(event=ev_time_edge, name='Q', size=5)
        q_t.products.add(p_t)
        CfP.objects.update_or_create(event=ev_time_edge, defaults={'deadline': now_dt + timedelta(hours=1)})

    annotated = list(Event.with_overview_status_annotations(Event.objects.filter(pk=ev_time_edge.pk), now_dt=now_dt))
    Event.attach_overview_ticket_availability(annotated, now_dt=now_dt)
    ev_loaded = annotated[0]
    assert {b['key'] for b in ev_loaded.get_overview_statuses(now_dt=now_dt)} == {'published', 'on_sale', 'cfp_open'}
    assert {b['key'] for b in ev_loaded.get_overview_statuses(now_dt=now_dt + timedelta(hours=2))} == {
        'published',
        'presale_over',
    }

    rf = RequestFactory()
    req = rf.get('/', {'status': ['on_sale']})
    req.user = user
    req.session = type('S', (), {'session_key': ''})()
    form = EventFilterForm(data=req.GET, request=req, organizer=organizer)
    assert form.is_valid(), form.errors
    assert 'no-web-channel' not in set(form.filter_qs(organizer.events.all()).values_list('slug', flat=True))


@pytest.mark.django_db
def test_overview_statuses_do_not_mutate_inactive_date_quotas(organizer):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        series = Event.objects.create(
            organizer=organizer,
            name='Series Inactive Quotas',
            slug='series-inactive-quotas',
            date_from=now_dt + timedelta(days=1),
            date_to=now_dt + timedelta(days=10),
            has_subevents=True,
            live=True,
            tickets_published=True,
        )
        single = Event.objects.create(
            organizer=organizer,
            name='Single Valid Quota',
            slug='single-valid-quota',
            date_from=now_dt + timedelta(days=1),
            date_to=now_dt + timedelta(days=2),
            has_subevents=False,
            live=True,
            tickets_published=True,
        )

    with scope(organizer=organizer, event=series):
        se_inactive = series.subevents.create(
            name='Inactive Date',
            date_from=now_dt + timedelta(days=2),
            date_to=now_dt + timedelta(days=3),
            active=False,
        )
        se_active = series.subevents.create(
            name='Active Date',
            date_from=now_dt + timedelta(days=4),
            date_to=now_dt + timedelta(days=5),
            active=True,
        )

        p_plain = Product.objects.create(event=series, name='Plain', default_price=Decimal('10.00'))
        q_plain_inactive = Quota.objects.create(
            event=series, subevent=se_inactive, name='Plain Inactive', size=0, close_when_sold_out=True, closed=False
        )
        q_plain_inactive.products.add(p_plain)
        q_plain_active = Quota.objects.create(
            event=series, subevent=se_active, name='Plain Active', size=5
        )
        q_plain_active.products.add(p_plain)

        p_tiered = Product.objects.create(event=series, name='Tiered', default_price=Decimal('15.00'))
        v_tier = ProductVariation.objects.create(product=p_tiered, value='Standard', position=1, active=True)
        q_var_inactive = Quota.objects.create(
            event=series, subevent=se_inactive, name='Var Inactive', size=0, close_when_sold_out=True, closed=False
        )
        q_var_inactive.variations.add(v_tier)

        p_bundled = Product.objects.create(
            event=series, name='Bundled', default_price=Decimal('5.00'), require_bundling=True
        )
        q_bundled_inactive = Quota.objects.create(
            event=series, subevent=se_inactive, name='Bundled Inactive', size=0, close_when_sold_out=True, closed=False
        )
        q_bundled_inactive.products.add(p_bundled)
        q_bundled_active = Quota.objects.create(
            event=series, subevent=se_active, name='Bundled Active', size=5
        )
        q_bundled_active.products.add(p_bundled)
        ProductBundle.objects.create(base_product=p_plain, bundled_product=p_bundled, count=1)

        p_bundled_var_host = Product.objects.create(
            event=series, name='Bundled Var Host', default_price=Decimal('20.00')
        )
        p_bundled_var_product = Product.objects.create(
            event=series, name='Bundled Var Product', default_price=Decimal('5.00'), require_bundling=True
        )
        v_bundled = ProductVariation.objects.create(product=p_bundled_var_product, value='BV', position=1, active=True)
        q_bundled_var_inactive = Quota.objects.create(
            event=series,
            subevent=se_inactive,
            name='Bundled Var Inactive',
            size=0,
            close_when_sold_out=True,
            closed=False,
        )
        q_bundled_var_inactive.variations.add(v_bundled)
        ProductBundle.objects.create(
            base_product=p_bundled_var_host,
            bundled_product=p_bundled_var_product,
            bundled_variation=v_bundled,
            count=1,
        )

    with scope(organizer=organizer, event=single):
        p_single = Product.objects.create(event=single, name='Single Ticket', default_price=Decimal('10.00'))
        q_single = Quota.objects.create(event=single, subevent=None, name='Single Q', size=5)
        q_single.products.add(p_single)

    assert 'on_sale' in [b['key'] for b in series.get_overview_statuses(now_dt=now_dt)]
    assert 'on_sale' in [b['key'] for b in single.get_overview_statuses(now_dt=now_dt)]

    for q in (q_plain_inactive, q_var_inactive, q_bundled_inactive, q_bundled_var_inactive):
        q.refresh_from_db()
        assert q.closed is False


@pytest.mark.django_db
def test_overview_statuses_zero_count_bundle_and_bundle_capacity(organizer):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        event = Event.objects.create(
            organizer=organizer,
            name='Zero Count Bundle',
            slug='zero-count-bundle',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )

    with scope(organizer=organizer, event=event):
        p_main = Product.objects.create(event=event, name='Main', default_price=Decimal('20.00'))
        p_addon = Product.objects.create(
            event=event, name='Addon', default_price=Decimal('5.00'), require_bundling=True
        )
        q_main = Quota.objects.create(event=event, name='QMain', size=5)
        q_main.products.add(p_main)
        bundle = ProductBundle.objects.create(base_product=p_main, bundled_product=p_addon, count=0)

        # Configured bundle with no quota membership still makes parent ineligible.
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published']

        # Zero-count bundle with zero-capacity quota keeps parent eligible.
        q_addon = Quota.objects.create(event=event, name='QAddon', size=0)
        q_addon.products.add(p_addon)
        q_addon.rebuild_cache(now_dt=now_dt)
        assert 'on_sale' in [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)]

        # Positive-count bundle with insufficient capacity makes parent unavailable.
        bundle.count = 2
        bundle.save()
        q_addon.size = 1
        q_addon.save()
        q_addon.rebuild_cache(now_dt=now_dt)
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published']

        # Positive-count bundle with sufficient capacity makes parent eligible.
        q_addon.size = 2
        q_addon.save()
        q_addon.rebuild_cache(now_dt=now_dt)
        assert 'on_sale' in [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)]


@pytest.mark.django_db
def test_overview_statuses_respect_hidden_if_available(organizer):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        ev_plain = Event.objects.create(
            organizer=organizer,
            name='Hidden Plain',
            slug='hidden-plain',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )
        ev_tiered = Event.objects.create(
            organizer=organizer,
            name='Hidden Tiered',
            slug='hidden-tiered',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )

    with scope(organizer=organizer, event=ev_plain):
        q_hiding_plain = Quota.objects.create(event=ev_plain, name='Hiding Plain', size=1)
        q_hiding_plain.rebuild_cache(now_dt=now_dt)
        p_plain = Product.objects.create(
            event=ev_plain,
            name='Late Bird Plain',
            default_price=Decimal('25.00'),
            hidden_if_available=q_hiding_plain,
        )
        q_plain = Quota.objects.create(event=ev_plain, name='Plain Q', size=5)
        q_plain.products.add(p_plain)
        q_plain.rebuild_cache(now_dt=now_dt)

        assert [b['key'] for b in ev_plain.get_overview_statuses(now_dt=now_dt)] == ['published']
        q_hiding_plain.size = 0
        q_hiding_plain.save()
        q_hiding_plain.rebuild_cache(now_dt=now_dt)
        assert 'on_sale' in [b['key'] for b in ev_plain.get_overview_statuses(now_dt=now_dt)]

    with scope(organizer=organizer, event=ev_tiered):
        q_hiding_tiered = Quota.objects.create(event=ev_tiered, name='Hiding Tiered', size=1)
        q_hiding_tiered.rebuild_cache(now_dt=now_dt)
        p_tiered = Product.objects.create(
            event=ev_tiered,
            name='Late Bird Tiered',
            default_price=Decimal('30.00'),
            hidden_if_available=q_hiding_tiered,
        )
        v_tiered = ProductVariation.objects.create(product=p_tiered, value='VIP', position=1, active=True)
        q_tiered = Quota.objects.create(event=ev_tiered, name='Tiered Q', size=5)
        q_tiered.variations.add(v_tiered)
        q_tiered.rebuild_cache(now_dt=now_dt)

        assert [b['key'] for b in ev_tiered.get_overview_statuses(now_dt=now_dt)] == ['published']
        q_hiding_tiered.size = 0
        q_hiding_tiered.save()
        q_hiding_tiered.rebuild_cache(now_dt=now_dt)
        assert 'on_sale' in [b['key'] for b in ev_tiered.get_overview_statuses(now_dt=now_dt)]


@pytest.mark.django_db
def test_overview_statuses_inactive_hidden_if_available_not_mutated(organizer):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        series = Event.objects.create(
            organizer=organizer,
            name='Series Inactive Hiding',
            slug='series-inactive-hiding',
            date_from=now_dt + timedelta(days=2),
            date_to=now_dt + timedelta(days=10),
            has_subevents=True,
            live=True,
            tickets_published=True,
        )

    with scope(organizer=organizer, event=series):
        se_inactive = series.subevents.create(
            name='Inactive Date',
            date_from=now_dt + timedelta(days=3),
            date_to=now_dt + timedelta(days=4),
            active=False,
        )
        se_active = series.subevents.create(
            name='Active Date',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            active=True,
        )
        q_hiding_inactive = Quota.objects.create(
            event=series,
            subevent=se_inactive,
            name='Inactive Hiding',
            size=5,
            close_when_sold_out=True,
            closed=False,
        )
        q_hiding_inactive.rebuild_cache(now_dt=now_dt)
        p_guarded = Product.objects.create(
            event=series,
            name='Guarded Ticket',
            default_price=Decimal('15.00'),
            hidden_if_available=q_hiding_inactive,
        )
        q_active = Quota.objects.create(event=series, subevent=se_active, name='Active Q', size=5)
        q_active.products.add(p_guarded)
        q_active.rebuild_cache(now_dt=now_dt)

        # Available inactive-date hiding quota still hides the product (matches public shop).
        assert [b['key'] for b in series.get_overview_statuses(now_dt=now_dt)] == ['published']

        # Sold-out inactive-date close_when_sold_out hiding quota must not be mutated to closed=True.
        q_hiding_inactive.size = 0
        q_hiding_inactive.save()
        if settings.HAS_REDIS:
            get_redis_connection('redis').hdel(
                f'quotas:{series.pk}:availabilitycache', str(q_hiding_inactive.pk)
            )
        assert 'on_sale' in [b['key'] for b in series.get_overview_statuses(now_dt=now_dt)]
        q_hiding_inactive.refresh_from_db()
        assert q_hiding_inactive.closed is False


@pytest.mark.django_db
def test_overview_statuses_talks_only_and_disabled_talks_component(organizer, user):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        talks_only = Event.objects.create(
            organizer=organizer,
            name='Talks Only Event',
            slug='talks-only-event',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            talks_published=True,
        )
        talks_disabled = Event.objects.create(
            organizer=organizer,
            name='Tickets Only Event',
            slug='tickets-only-event',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            talks_published=True,
        )
        talks_migrated = Event.objects.create(
            organizer=organizer,
            name='Migrated Talks Event',
            slug='migrated-talks-event',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            talks_published=True,
        )

    for ev, create_for, talk_schedule_public in (
        (talks_only, EventCreatedFor.TALK.value, None),
        (talks_disabled, EventCreatedFor.TICKET.value, None),
        (talks_migrated, EventCreatedFor.TICKET.value, True),
    ):
        ev.settings.set('create_for', create_for)
        if talk_schedule_public is not None:
            ev.settings.set('talk_schedule_public', talk_schedule_public)
        with scope(organizer=organizer, event=ev):
            ev.feature_flags['show_schedule'] = True
            ev.save(update_fields=['feature_flags'])
            CfP.objects.get_or_create(event=ev, defaults={'headline': 'Open CfP'})
            Schedule.objects.create(event=ev, version='1.0', published=now_dt - timedelta(hours=1))

    talks_only_keys = [b['key'] for b in talks_only.get_overview_statuses(now_dt=now_dt)]
    assert 'cfp_open' in talks_only_keys
    assert 'schedule_published' in talks_only_keys

    talks_disabled_keys = [b['key'] for b in talks_disabled.get_overview_statuses(now_dt=now_dt)]
    assert 'cfp_open' not in talks_disabled_keys
    assert 'schedule_published' not in talks_disabled_keys

    talks_migrated_keys = [b['key'] for b in talks_migrated.get_overview_statuses(now_dt=now_dt)]
    assert 'cfp_open' in talks_migrated_keys
    assert 'schedule_published' in talks_migrated_keys

    req = RequestFactory().get('/')
    req.user = user
    qs = Event.objects.filter(pk__in=[talks_only.pk, talks_disabled.pk, talks_migrated.pk])
    cfp_form = EventFilterForm(data={'status': ['cfp_open']}, request=req, organizer=organizer)
    assert cfp_form.is_valid(), cfp_form.errors
    assert set(cfp_form.filter_qs(qs).values_list('pk', flat=True)) == {talks_only.pk, talks_migrated.pk}

    schedule_form = EventFilterForm(data={'status': ['schedule_published']}, request=req, organizer=organizer)
    assert schedule_form.is_valid(), schedule_form.errors
    assert set(schedule_form.filter_qs(qs).values_list('pk', flat=True)) == {talks_only.pk, talks_migrated.pk}


@pytest.mark.django_db
def test_overview_statuses_meetup_never_shows_talks_statuses(organizer, user):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        meetup = Event.objects.create(
            organizer=organizer,
            name='Meetup Event',
            slug='meetup-event',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            talks_published=True,
        )

    meetup.settings.set('event_type', 'meetup')
    meetup.settings.set('create_for', EventCreatedFor.BOTH.value)
    meetup.settings.set('talk_schedule_public', True)
    with scope(organizer=organizer, event=meetup):
        meetup.feature_flags['show_schedule'] = True
        meetup.save(update_fields=['feature_flags'])
        CfP.objects.get_or_create(event=meetup, defaults={'headline': 'Open CfP'})
        Schedule.objects.create(event=meetup, version='1.0', published=now_dt - timedelta(hours=1))

    meetup_keys = [b['key'] for b in meetup.get_overview_statuses(now_dt=now_dt)]
    assert 'cfp_open' not in meetup_keys
    assert 'schedule_published' not in meetup_keys

    req = RequestFactory().get('/')
    req.user = user
    qs = Event.objects.filter(pk=meetup.pk)
    for status_key in ('cfp_open', 'schedule_published'):
        form = EventFilterForm(data={'status': [status_key]}, request=req, organizer=organizer)
        assert form.is_valid(), form.errors
        assert not form.filter_qs(qs).exists()


@pytest.mark.django_db
@override_settings(DEBUG=True)
def test_overview_pages_do_not_close_sold_out_quotas(organizer_client, organizer, event):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        event.live = True
        event.tickets_published = True
        event.date_from = now_dt + timedelta(days=5)
        event.date_to = now_dt + timedelta(days=6)
        event.save()

    with scope(organizer=organizer, event=event):
        prod = Product.objects.create(event=event, name='Sold Out Ticket', default_price=Decimal('10.00'))
        quota = Quota.objects.create(
            event=event,
            name='Sold Out Main',
            size=0,
            close_when_sold_out=True,
            closed=False,
        )
        quota.products.add(prod)

    urls = [
        reverse('eventyay_common:organizer.events', kwargs={'organizer': organizer.slug}),
        reverse('eventyay_common:events'),
        reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug}) + '?refresh=1',
    ]
    for url in urls:
        response = organizer_client.get(url)
        assert response.status_code == 200

    with scope(organizer=organizer, event=event):
        quota.refresh_from_db()
        assert quota.closed is False
        assert not LogEntry.objects.filter(
            event=event,
            action_type='eventyay.event.quota.closed',
        ).exists()

        quota.size = 5
        quota.save(update_fields=['size'])
        if settings.HAS_REDIS:
            get_redis_connection('redis').hdel(
                f'quotas:{event.pk}:availabilitycache', str(quota.pk)
            )

    assert 'on_sale' in [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)]

    with scope(organizer=organizer, event=event):
        quota.size = 0
        quota.save(update_fields=['size'])
        qa = QuotaAvailability()
        qa.queue(quota)
        qa.compute(now_dt=now_dt)
        quota.refresh_from_db()
        assert quota.closed is True
        assert LogEntry.objects.filter(
            event=event,
            action_type='eventyay.event.quota.closed',
        ).exists()


@pytest.mark.django_db
def test_overview_statuses_min_per_order_across_variations(organizer):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        event = Event.objects.create(
            organizer=organizer,
            name='Min Per Order Event',
            slug='min-per-order-event',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )

    with scope(organizer=organizer, event=event):
        # 1. Product without variations: min_per_order=2 with only 1 ticket -> not on_sale
        simple = Product.objects.create(
            event=event,
            name='Simple Min2',
            default_price=Decimal('10.00'),
            min_per_order=2,
        )
        q_simple = Quota.objects.create(event=event, name='Simple Q', size=1)
        q_simple.products.add(simple)
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published']

        # 2. Product with min_per_order=1 and 1 ticket -> on_sale
        simple.min_per_order = 1
        simple.save(update_fields=['min_per_order'])
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published', 'on_sale']
        q_simple.products.clear()

        # 3. Product with variations sharing 1-ticket quota: min_per_order=2 -> not on_sale
        varied = Product.objects.create(
            event=event,
            name='Varied Min2',
            default_price=Decimal('20.00'),
            min_per_order=2,
        )
        v1 = ProductVariation.objects.create(product=varied, value='A', active=True)
        v2 = ProductVariation.objects.create(product=varied, value='B', active=True)
        q_shared = Quota.objects.create(event=event, name='Shared Q', size=1)
        q_shared.variations.add(v1, v2)
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published']

        # 4. Separate 1-ticket quotas per variation: 1 + 1 >= min_per_order=2 -> on_sale
        q_shared.variations.clear()
        q_v1 = Quota.objects.create(event=event, name='V1 Q', size=1)
        q_v2 = Quota.objects.create(event=event, name='V2 Q', size=1)
        q_v1.variations.add(v1)
        q_v2.variations.add(v2)
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published', 'on_sale']

        # 5. Single variation with only 1 ticket remaining (v2 sold out): min_per_order=2 -> not on_sale
        q_v2.size = 0
        q_v2.save(update_fields=['size'])
        if settings.HAS_REDIS:
            get_redis_connection('redis').hdel(
                f'quotas:{event.pk}:availabilitycache', str(q_v2.pk)
            )
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published']

        # 6. Unlimited quota satisfies min_per_order=2 -> on_sale
        q_v2.size = None
        q_v2.save(update_fields=['size'])
        if settings.HAS_REDIS:
            get_redis_connection('redis').hdel(
                f'quotas:{event.pk}:availabilitycache', str(q_v2.pk)
            )
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published', 'on_sale']


@pytest.mark.django_db
def test_overview_statuses_min_per_order_overlapping_quotas(organizer):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        event = Event.objects.create(
            organizer=organizer,
            name='Overlapping Quotas Event',
            slug='overlapping-quotas-event',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )

    with scope(organizer=organizer, event=event):
        prod = Product.objects.create(
            event=event,
            name='Overlapping Min2',
            default_price=Decimal('15.00'),
            min_per_order=2,
        )
        v1 = ProductVariation.objects.create(product=prod, value='V1', active=True, position=1)
        v2 = ProductVariation.objects.create(product=prod, value='V2', active=True, position=2)
        v3 = ProductVariation.objects.create(product=prod, value='V3', active=True, position=3)
        q1 = Quota.objects.create(event=event, name='Q1', size=1)
        q2 = Quota.objects.create(event=event, name='Q2', size=1)
        q3 = Quota.objects.create(event=event, name='Q3', size=1)
        q4 = Quota.objects.create(event=event, name='Q4', size=1)
        q5 = Quota.objects.create(event=event, name='Q5', size=1)
        q6 = Quota.objects.create(event=event, name='Q6', size=1)

        # Counterexample A (unequal quota counts): v1={q1,q2}, v2={q1,q3,q4}, v3={q2,q5,q6} -> v2+v3 = 2 -> on_sale
        q1.variations.add(v1, v2)
        q2.variations.add(v1, v3)
        q3.variations.add(v2)
        q4.variations.add(v2)
        q5.variations.add(v3)
        q6.variations.add(v3)
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published', 'on_sale']

        # Counterexample B (equal quota counts): v1={q1,q2}, v2={q1,q3}, v3={q2,q4} -> v2+v3 = 2 -> on_sale
        q4.variations.remove(v2)
        q5.variations.remove(v3)
        q6.variations.remove(v3)
        q4.variations.add(v3)
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published', 'on_sale']

        # Impossible overlapping combination: v1={q1,q2}, v2={q1,q3}, v3={q2,q3} -> max 1 -> not on_sale
        q4.variations.remove(v3)
        q3.variations.add(v3)
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published']


@pytest.mark.django_db
def test_overview_statuses_min_per_order_shared_and_independent_quotas(organizer, user):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        event = Event.objects.create(
            organizer=organizer,
            name='Shared And Independent Quotas Event',
            slug='shared-and-independent-quotas-event',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )

    with scope(organizer=organizer, event=event):
        prod = Product.objects.create(
            event=event,
            name='Mixed Quotas Min3',
            default_price=Decimal('15.00'),
            min_per_order=3,
        )
        v_a = ProductVariation.objects.create(product=prod, value='A', active=True, position=1)
        v_b = ProductVariation.objects.create(product=prod, value='B', active=True, position=2)
        v_c = ProductVariation.objects.create(product=prod, value='C', active=True, position=3)
        q_shared = Quota.objects.create(event=event, name='Shared AB', size=1)
        q_shared.variations.add(v_a, v_b)
        q_ind = Quota.objects.create(event=event, name='Independent C', size=1)
        q_ind.variations.add(v_c)

        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published']
        assert _status_filter_slugs(organizer, user, ['on_sale']) == set()


@pytest.mark.django_db
def test_overview_statuses_min_per_order_zero_count_bundle(organizer, user):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        event = Event.objects.create(
            organizer=organizer,
            name='Min Order Zero Bundle Event',
            slug='min-order-zero-bundle-event',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )

    with scope(organizer=organizer, event=event):
        p_main = Product.objects.create(
            event=event,
            name='Main Min2',
            default_price=Decimal('20.00'),
            min_per_order=2,
        )
        p_addon = Product.objects.create(
            event=event,
            name='Zero Addon',
            default_price=Decimal('5.00'),
            require_bundling=True,
        )
        q_main = Quota.objects.create(event=event, name='QMain', size=2)
        q_main.products.add(p_main)
        q_addon = Quota.objects.create(event=event, name='QAddon', size=0)
        q_addon.products.add(p_addon)
        ProductBundle.objects.create(base_product=p_main, bundled_product=p_addon, count=0)

        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published', 'on_sale']
        assert _status_filter_slugs(organizer, user, ['on_sale']) == {'min-order-zero-bundle-event'}


def _assert_cart_rejected(event, product, *, variation=None, subevent=None):
    cm = CartManager(event=event, cart_id=f'test-cart-{event.slug}', sales_channel='web')
    item = {'product': product.pk, 'variation': variation.pk if variation else None, 'count': 1}
    if subevent is not None:
        item['subevent'] = subevent.pk
    with pytest.raises(CartError):
        cm.add_new_products([item])
        cm.commit()


def _assert_cart_accepted(event, product, *, variation=None, subevent=None):
    cm = CartManager(event=event, cart_id=f'test-cart-ok-{event.slug}', sales_channel='web')
    item = {'product': product.pk, 'variation': variation.pk if variation else None, 'count': 1}
    if subevent is not None:
        item['subevent'] = subevent.pk
    cm.add_new_products([item])
    cm.commit()


@pytest.mark.django_db
def test_overview_statuses_required_bundle_eligibility_matches_checkout(organizer, user):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        event = Event.objects.create(
            organizer=organizer,
            name='Bundle Eligibility Event',
            slug='bundle-eligibility-event',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )

    with scope(organizer=organizer, event=event):
        p_main = Product.objects.create(event=event, name='Main Ticket', default_price=Decimal('20.00'))
        p_bundled = Product.objects.create(
            event=event,
            name='Bundled Item',
            default_price=Decimal('5.00'),
            require_bundling=True,
            active=False,
        )
        q_main = Quota.objects.create(event=event, name='QMain', size=10)
        q_main.products.add(p_main)
        q_bundled = Quota.objects.create(event=event, name='QBundled', size=10)
        q_bundled.products.add(p_bundled)
        ProductBundle.objects.create(base_product=p_main, bundled_product=p_bundled, count=1)

        # 1. Bundled product is inactive -> overview, filter, and checkout agree: not on sale.
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published']
        assert _status_filter_slugs(organizer, user, ['on_sale']) == set()
        _assert_cart_rejected(event, p_main)

        # 2. Bundled product sale starts next week -> overview, filter, and checkout agree: not on sale.
        p_bundled.active = True
        p_bundled.available_from = now_dt + timedelta(days=7)
        p_bundled.save()
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published']
        assert _status_filter_slugs(organizer, user, ['on_sale']) == set()
        _assert_cart_rejected(event, p_main)

        # 3. Bundled product is not available on the web sales channel -> not on sale.
        p_bundled.available_from = None
        p_bundled.sales_channels = ['pretixpos']
        p_bundled.save()
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published']
        assert _status_filter_slugs(organizer, user, ['on_sale']) == set()
        _assert_cart_rejected(event, p_main)

        # 4. Control: bundled product is enabled and available on web -> on sale everywhere.
        p_bundled.sales_channels = ['web']
        p_bundled.save()
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published', 'on_sale']
        assert _status_filter_slugs(organizer, user, ['on_sale']) == {'bundle-eligibility-event'}
        _assert_cart_accepted(event, p_main)


@pytest.mark.django_db
def test_overview_statuses_series_required_bundle_date_disabled_matches_checkout(organizer, user):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        series = Event.objects.create(
            organizer=organizer,
            name='Series Bundle Event',
            slug='series-bundle-event',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            has_subevents=True,
            live=True,
            tickets_published=True,
        )

    with scope(organizer=organizer, event=series):
        se = series.subevents.create(
            name='Only Active Date',
            date_from=now_dt + timedelta(days=5),
            active=True,
        )
        p_main = Product.objects.create(event=series, name='Main Ticket', default_price=Decimal('20.00'))
        p_bundled = Product.objects.create(
            event=series,
            name='Bundled Item',
            default_price=Decimal('5.00'),
            require_bundling=True,
        )
        q_main = Quota.objects.create(event=series, subevent=se, name='QMain', size=10)
        q_main.products.add(p_main)
        q_bundled = Quota.objects.create(event=series, subevent=se, name='QBundled', size=10)
        q_bundled.products.add(p_bundled)
        bundle = ProductBundle.objects.create(base_product=p_main, bundled_product=p_bundled, count=1)

        # 1. Bundled product disabled for the only active date -> not on sale.
        sep = SubEventProduct.objects.create(subevent=se, product=p_bundled, disabled=True)
        assert [b['key'] for b in series.get_overview_statuses(now_dt=now_dt)] == ['published']
        assert _status_filter_slugs(organizer, user, ['on_sale']) == set()
        _assert_cart_rejected(series, p_main, subevent=se)

        # 2. Re-enable bundled product, disable bundled variation for the only active date -> not on sale.
        sep.delete()
        v_bundled = ProductVariation.objects.create(product=p_bundled, value='Standard', active=True)
        q_bundled.products.clear()
        q_bundled.variations.add(v_bundled)
        bundle.bundled_variation = v_bundled
        bundle.save()
        sep_var = SubEventProductVariation.objects.create(subevent=se, variation=v_bundled, disabled=True)
        assert [b['key'] for b in series.get_overview_statuses(now_dt=now_dt)] == ['published']
        assert _status_filter_slugs(organizer, user, ['on_sale']) == set()
        _assert_cart_rejected(series, p_main, subevent=se)

        # 3. Control: re-enable bundled variation for the active date -> on sale everywhere.
        sep_var.delete()
        assert [b['key'] for b in series.get_overview_statuses(now_dt=now_dt)] == ['published', 'on_sale']
        assert _status_filter_slugs(organizer, user, ['on_sale']) == {'series-bundle-event'}
        _assert_cart_accepted(series, p_main, subevent=se)


@pytest.mark.django_db
def test_overview_statuses_required_bundled_variation_eligibility_matches_checkout(organizer, user):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        event = Event.objects.create(
            organizer=organizer,
            name='Bundled Variation Eligibility Event',
            slug='bundled-variation-eligibility-event',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )

    with scope(organizer=organizer, event=event):
        p_main = Product.objects.create(event=event, name='Main Ticket', default_price=Decimal('20.00'))
        p_bundled = Product.objects.create(
            event=event,
            name='Bundled Tiered Item',
            default_price=Decimal('5.00'),
            require_bundling=True,
            start_next_variation_on_sellout=True,
        )
        v1 = ProductVariation.objects.create(
            product=p_bundled,
            value='Early',
            position=1,
            active=False,
        )
        v2 = ProductVariation.objects.create(
            product=p_bundled,
            value='Regular',
            position=2,
            active=True,
            available_from=now_dt + timedelta(days=7),
        )
        q_main = Quota.objects.create(event=event, name='QMain', size=10)
        q_main.products.add(p_main)
        q_v1 = Quota.objects.create(event=event, name='QV1', size=1)
        q_v1.variations.add(v1)
        q_v2 = Quota.objects.create(event=event, name='QV2', size=5)
        q_v2.variations.add(v2)

        # 1. Bundled product has variations, but bundle has no bundled_variation selected -> not on sale.
        bundle = ProductBundle.objects.create(base_product=p_main, bundled_product=p_bundled, count=1)
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published']
        assert _status_filter_slugs(organizer, user, ['on_sale']) == set()
        _assert_cart_rejected(event, p_main)

        # 2. Selected bundled variation is inactive -> not on sale.
        bundle.bundled_variation = v1
        bundle.save()
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published']
        assert _status_filter_slugs(organizer, user, ['on_sale']) == set()
        _assert_cart_rejected(event, p_main)

        # 3. Selected bundled variation is expired -> not on sale.
        v1.active = True
        v1.available_until = now_dt - timedelta(hours=1)
        v1.save()
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published']
        assert _status_filter_slugs(organizer, user, ['on_sale']) == set()
        _assert_cart_rejected(event, p_main)

        # 4. Next bundled variation with start_next_variation_on_sellout remains unavailable while v1 has stock.
        v1.available_until = None
        v1.save()
        q_v1.rebuild_cache(now_dt=now_dt)
        bundle.bundled_variation = v2
        bundle.save()
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published']
        assert _status_filter_slugs(organizer, user, ['on_sale']) == set()
        _assert_cart_rejected(event, p_main)

        # 5. Once v1 sells out, v2 opens early and becomes available everywhere.
        q_v1.size = 0
        q_v1.save()
        q_v1.rebuild_cache(now_dt=now_dt)
        assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published', 'on_sale']
        assert _status_filter_slugs(organizer, user, ['on_sale']) == {'bundled-variation-eligibility-event'}
        _assert_cart_accepted(event, p_main)


@pytest.mark.django_db
def test_overview_statuses_min_per_order_respects_max_order_limits(organizer, user):
    now_dt = timezone.now()
    with scope(organizer=organizer):
        event = Event.objects.create(
            organizer=organizer,
            name='Max Order Limit Event',
            slug='max-order-limit-event',
            date_from=now_dt + timedelta(days=5),
            date_to=now_dt + timedelta(days=6),
            live=True,
            tickets_published=True,
        )

    gs = GlobalSettingsObject()
    previous_max = gs.settings.get('max_products_per_order', default=None)

    try:
        with scope(organizer=organizer, event=event):
            prod = Product.objects.create(
                event=event,
                name='Min3 Ticket',
                default_price=Decimal('10.00'),
                min_per_order=3,
            )
            quota = Quota.objects.create(event=event, name='Q', size=10)
            quota.products.add(prod)

            # A. min_per_order=3, quota=10, global max_products_per_order=2 -> not on_sale, checkout rejects 1, 2, 3
            gs.settings.set('max_products_per_order', 2)
            assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published']
            assert _status_filter_slugs(organizer, user, ['on_sale']) == set()
            for count in (1, 2, 3):
                cm = CartManager(event=event, cart_id=f'test-cart-max-{count}', sales_channel='web')
                with pytest.raises(CartError):
                    cm.add_new_products([{'product': prod.pk, 'variation': None, 'count': count}])
                    cm.commit()

            # B. global max_products_per_order=3 -> on_sale, filter includes event, checkout accepts 3
            gs.settings.set('max_products_per_order', 3)
            assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published', 'on_sale']
            assert _status_filter_slugs(organizer, user, ['on_sale']) == {'max-order-limit-event'}
            cm_ok_3 = CartManager(event=event, cart_id='test-cart-max-ok-3', sales_channel='web')
            cm_ok_3.add_new_products([{'product': prod.pk, 'variation': None, 'count': 3}])
            cm_ok_3.commit()

            # C. global max_products_per_order=0 (unlimited) -> on_sale, filter includes event, checkout accepts 3
            gs.settings.set('max_products_per_order', 0)
            assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published', 'on_sale']
            assert _status_filter_slugs(organizer, user, ['on_sale']) == {'max-order-limit-event'}
            cm_ok_unlim = CartManager(event=event, cart_id='test-cart-max-ok-unlim', sales_channel='web')
            cm_ok_unlim.add_new_products([{'product': prod.pk, 'variation': None, 'count': 3}])
            cm_ok_unlim.commit()

            # D. product min_per_order > product max_per_order -> not on_sale, checkout rejects
            prod.max_per_order = 2
            prod.save(update_fields=['max_per_order'])
            assert [b['key'] for b in event.get_overview_statuses(now_dt=now_dt)] == ['published']
            assert _status_filter_slugs(organizer, user, ['on_sale']) == set()
            for count in (1, 2, 3):
                cm = CartManager(event=event, cart_id=f'test-cart-prod-max-{count}', sales_channel='web')
                with pytest.raises(CartError):
                    cm.add_new_products([{'product': prod.pk, 'variation': None, 'count': count}])
                    cm.commit()
    finally:
        if previous_max is not None:
            gs.settings.set('max_products_per_order', previous_max)
        else:
            try:
                del gs.settings['max_products_per_order']
            except KeyError:
                pass
