from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.test import Client, RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import (
    CfP,
    Event,
    Order,
    OrderPosition,
    Organizer,
    Product,
    ProductVariation,
    Quota,
    Schedule,
    SubEventProduct,
    SubEventProductVariation,
)
from eventyay.base.models.auth import StaffSession
from eventyay.base.models.event import evaluate_ticket_availability_for_events
from eventyay.control.forms.filter import EventFilterForm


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
        ev_past_series = Event.objects.create(
            organizer=organizer,
            name='Past Series',
            slug='filter-past-series',
            date_from=now_dt - timedelta(days=5),
            date_to=now_dt - timedelta(days=4),
            has_subevents=True,
            live=True,
        )

    with scope(organizer=organizer, event=ev_on_sale):
        p = Product.objects.create(event=ev_on_sale, name='Ticket', default_price=Decimal('10.00'))
        q = Quota.objects.create(event=ev_on_sale, name='Main', size=10)
        q.products.add(p)

    with scope(organizer=organizer, event=ev_cfp):
        CfP.objects.update_or_create(event=ev_cfp, defaults={'deadline': now_dt + timedelta(days=2)})

    with scope(organizer=organizer, event=ev_past_series):
        ev_past_series.subevents.create(
            name='Ended',
            date_from=now_dt - timedelta(days=3),
            date_to=now_dt - timedelta(days=2),
            active=True,
        )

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
    assert _filtered_slugs(['past']) == {'filter-past-series'}
    assert _filtered_slugs(['live']) == {'filter-on-sale', 'filter-cfp'}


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
        html = response.content.decode()
        for label in (
            'Published',
            'Tickets on sale',
            'Call for proposals open',
            'Schedule published',
            'Online event available',
        ):
            assert label in html, f'Missing {label!r} in {url}'

    # Draft event explicitly requested on My Events (?status=draft) and other overviews
    with scope(organizer=organizer):
        event.live = False
        event.save()
    for idx, url in enumerate(urls):
        from bs4 import BeautifulSoup

        active_client = admin_client if idx == 3 else organizer_client
        target_url = f'{url}&status=draft' if '?' in url else f'{url}?status=draft'
        response = active_client.get(target_url)
        assert response.status_code == 200
        tbody_text = ''.join(t.get_text() for t in BeautifulSoup(response.content, 'html.parser').select('tbody'))
        assert str(event.name) in tbody_text
        assert 'Draft' in tbody_text
        assert 'Tickets on sale' not in tbody_text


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
