from datetime import timedelta
from decimal import Decimal

import pytest
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import (
    CfP,
    Event,
    Order,
    OrderPosition,
    Product,
    ProductVariation,
    Quota,
    Schedule,
)
from eventyay.base.models.auth import StaffSession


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
        # Respects supplied now_dt when shifted into variation's sales window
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
        # Sell out v1 -> v2 opens early -> Tickets on sale
        order = Order.objects.create(
            event=event,
            status=Order.STATUS_PAID,
            expires=now_dt + timedelta(days=1),
            total=20,
        )
        OrderPosition.objects.create(order=order, product=tiered, variation=v1, price=20)
        assert [s['key'] for s in event.get_overview_statuses(now_dt)] == ['published', 'on_sale']


@pytest.mark.django_db
def test_overview_statuses_series_active_subevents_and_now_dt(organizer):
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
        annotated = Event.attach_overview_ticket_availability(
            Event.with_overview_status_annotations(Event.objects.filter(pk=series.pk), now_dt=now_dt),
            now_dt=now_dt,
        )[0]
        assert [s['key'] for s in annotated.overview_statuses] == ['published']

        # Active ended subevent + inactive future subevent -> Presale over (active subevents only)
        ended_sub = series.subevents.create(
            name='Active Ended',
            date_from=now_dt - timedelta(days=3),
            date_to=now_dt - timedelta(days=2),
            active=True,
        )
        q_ended = Quota.objects.create(event=series, subevent=ended_sub, name='Ended Q', size=10)
        q_ended.products.add(prod)
        annotated = Event.attach_overview_ticket_availability(
            Event.with_overview_status_annotations(Event.objects.filter(pk=series.pk), now_dt=now_dt),
            now_dt=now_dt,
        )[0]
        assert [s['key'] for s in annotated.get_overview_statuses(now_dt)] == ['published', 'presale_over']

        # CFP deadline respects supplied now_dt
        series.talks_published = True
        series.save()
        series.settings.set('create_for', 'all')
        with scope(event=series):
            cfp, _ = CfP.objects.update_or_create(event=series, defaults={'deadline': now_dt + timedelta(hours=2)})
            series.cfp = cfp
        assert 'cfp_open' in [s['key'] for s in series.get_overview_statuses(now_dt)]
        assert 'cfp_open' not in [s['key'] for s in series.get_overview_statuses(now_dt + timedelta(hours=3))]

        # Active subevent with future presale_start when parent event.presale_start is None -> Presale not started
        series.talks_published = False
        series.save()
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
        annotated = Event.attach_overview_ticket_availability(
            Event.with_overview_status_annotations(Event.objects.filter(pk=series.pk), now_dt=now_dt),
            now_dt=now_dt,
        )[0]
        assert [s['key'] for s in annotated.get_overview_statuses(now_dt)] == ['published', 'presale_not_started']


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
        with scope(event=event):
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
        active_client = admin_client if idx == 3 else organizer_client
        target_url = f'{url}&status=draft' if '?' in url else f'{url}?status=draft'
        response = active_client.get(target_url)
        assert response.status_code == 200
        html = response.content.decode()
        assert str(event.name) in html
        assert 'Draft' in html
        assert 'Tickets on sale' not in html
