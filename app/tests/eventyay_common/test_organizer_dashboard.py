import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django_scopes import scopes_disabled

from eventyay.base.models import Event, Order, OrderPayment


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL="https://testserver")
def test_organizer_dashboard_onboarding_state(organizer_client, organizer):
    url = reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug})
    response = organizer_client.get(url)
    assert response.status_code == 200
    content = response.content.decode()
    ctx = response.context

    assert ctx['is_onboarding'] is True
    assert 'Getting started' in content or 'getting started' in content.lower()
    assert 'At a glance' in content
    assert 'Event portfolio' in content
    assert 'Organizer tools' in content
    assert 'od-dashboard' in content
    assert ctx['kpi_cards']
    assert len(ctx['kpi_cards']) == 8
    assert ctx['getting_started']


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL="https://testserver")
def test_organizer_dashboard_data_rich_state(organizer_client, organizer, event, team):
    with scopes_disabled():
        event.live = True
        event.date_from = timezone.now()
        event.save()
        Order.objects.create(
            event=event,
            code='DASH1',
            status=Order.STATUS_PAID,
            datetime=timezone.now(),
            total=25.0,
            locale='en',
        )
        team.can_view_orders = True
        team.save()

    url = reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug})
    response = organizer_client.get(url + '?refresh=1')
    assert response.status_code == 200
    content = response.content.decode()
    ctx = response.context

    assert ctx['is_onboarding'] is False
    assert ctx['portfolio_events']
    assert 'Event portfolio' in content
    assert str(event.name) in content
    assert 'Create event' in content or 'od-btn-primary' in content


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL="https://testserver")
def test_organizer_dashboard_revenue_currency_filter(organizer_client, organizer, event, team):
    with scopes_disabled():
        event.live = True
        event.currency = 'USD'
        event.date_from = timezone.now()
        event.save()
        event_inr = Event.objects.create(
            organizer=organizer,
            name='INR Event',
            slug='inr-event',
            live=True,
            currency='INR',
            date_from=timezone.now(),
        )
        team.can_view_orders = True
        team.all_events = True
        team.save()

        order_usd = Order.objects.create(
            event=event,
            code='CURUSD',
            status=Order.STATUS_PAID,
            datetime=timezone.now(),
            total=100,
            locale='en',
        )
        OrderPayment.objects.create(
            order=order_usd,
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=100,
            provider='manual',
            payment_date=timezone.now(),
        )
        order_inr = Order.objects.create(
            event=event_inr,
            code='CURINR',
            status=Order.STATUS_PAID,
            datetime=timezone.now(),
            total=750,
            locale='en',
        )
        OrderPayment.objects.create(
            order=order_inr,
            state=OrderPayment.PAYMENT_STATE_CONFIRMED,
            amount=750,
            provider='manual',
            payment_date=timezone.now(),
        )

    url = reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug})
    response = organizer_client.get(url + '?refresh=1')
    assert response.status_code == 200
    content = response.content.decode()
    ctx = response.context

    assert 'data-od-revenue-filter' in content
    assert 'od-revenue-currency' in content
    assert 'data-od-auto-submit' not in content
    revenue_card = next(card for card in ctx['kpi_cards'] if card.get('currencies'))
    assert set(revenue_card['currencies']) == {'USD', 'INR'}
    assert len(revenue_card['revenue_options']) == 2

    filtered = organizer_client.get(url + '?revenue_currency=INR&refresh=1')
    assert filtered.status_code == 200
    filtered_content = filtered.content.decode()
    assert 'data-od-revenue-filter' in filtered_content
    assert '>Apply<' not in filtered_content
    filtered_card = next(
        card for card in filtered.context['kpi_cards'] if card.get('currencies')
    )
    assert filtered_card['selected_currency'] == 'INR'
    assert filtered_card['value_is_money'] is True
    assert filtered.context['selected_revenue_currency'] == 'INR'
    # Full list stays in the DOM for client-side filtering
    assert len(filtered.context['top_events']) >= 2
    assert {row['currency'] for row in filtered.context['top_events']} >= {'USD', 'INR'}


@pytest.mark.django_db
@override_settings(EVENTYAY_OBLIGATORY_2FA=False, SITE_URL="https://testserver")
def test_event_overview_statuses_consistent_across_all_four_views(
    organizer_client, staff_user, organizer, event, team
):
    from datetime import timedelta
    from decimal import Decimal

    from django.test import Client

    from eventyay.base.models import CfP, Product, Quota, Schedule
    from eventyay.base.models.auth import StaffSession

    with scopes_disabled():
        event.live = True
        event.tickets_published = False
        event.date_from = timezone.now() + timedelta(days=5)
        event.date_to = timezone.now() + timedelta(days=6)
        event.save()
        team.can_view_orders = True
        team.save()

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

    # 1. Published event with no active components -> Published only, never On sale
    def _event_row_text(html_bytes):
        soup = BeautifulSoup(html_bytes, 'html.parser')
        for tr in soup.select('tbody tr'):
            text = tr.get_text(' ', strip=True)
            if str(event.name) in text:
                return text
        raise AssertionError(f'Event row for {event.name!r} not found in tbody')

    for idx, url in enumerate(urls):
        active_client = admin_client if idx == 3 else organizer_client
        response = active_client.get(url)
        assert response.status_code == 200
        row_text = _event_row_text(response.content)
        assert 'Published' in row_text
        assert 'On sale' not in row_text
        assert 'Tickets on sale' not in row_text

    # 2. Enable active tickets + CFP + Schedule + Video + Test mode -> all appear together
    with scopes_disabled():
        event.tickets_published = True
        event.talks_published = True
        event.testmode = True
        event.save()
        event.settings.set('create_for', 'all')
        event.settings.set('show_schedule', True)
        event.settings.set('venueless_url', 'https://video.example.com/room')
        event.settings.set('venueless_issuer', 'issuer')
        event.settings.set('venueless_audience', 'audience')
        event.settings.set('venueless_secret', 'secret')
        event.settings.set('venueless_show_public_link', True)

        product = Product.objects.create(event=event, name='Ticket', default_price=Decimal('10.00'))
        quota = Quota.objects.create(event=event, name='Main', size=20)
        quota.products.add(product)
        CfP.objects.update_or_create(event=event, defaults={'deadline': timezone.now() + timedelta(days=2)})
        Schedule.objects.create(event=event, version='1.0', published=timezone.now() - timedelta(minutes=1))

    expected_labels = [
        'Published',
        'Test mode',
        'Tickets on sale',
        'Call for proposals open',
        'Schedule published',
        'Online event available',
    ]
    for idx, url in enumerate(urls):
        active_client = admin_client if idx == 3 else organizer_client
        response = active_client.get(url)
        assert response.status_code == 200
        row_text = _event_row_text(response.content)
        for label in expected_labels:
            assert label in row_text, f'Missing {label!r} in {url}'

    # 3. Presale not started and Presale over across all four views
    with scopes_disabled():
        event.talks_published = False
        event.testmode = False
        event.settings.set('venueless_show_public_link', False)
        event.presale_start = timezone.now() + timedelta(days=1)
        event.save()

    for idx, url in enumerate(urls):
        active_client = admin_client if idx == 3 else organizer_client
        response = active_client.get(url)
        assert response.status_code == 200
        tbody_text = ''.join(t.get_text() for t in BeautifulSoup(response.content, 'html.parser').select('tbody'))
        assert 'Published' in tbody_text
        assert 'Presale not started' in tbody_text
        assert 'Tickets on sale' not in tbody_text

    with scopes_disabled():
        event.presale_start = None
        event.presale_end = timezone.now() - timedelta(hours=1)
        event.save()

    for idx, url in enumerate(urls):
        active_client = admin_client if idx == 3 else organizer_client
        response = active_client.get(url)
        assert response.status_code == 200
        tbody_text = ''.join(t.get_text() for t in BeautifulSoup(response.content, 'html.parser').select('tbody'))
        assert 'Published' in tbody_text
        assert 'Presale over' in tbody_text
        assert 'Tickets on sale' not in tbody_text

    # 4. Draft event across all four views (My Events defaults to Live tab, so request ?status=draft)
    with scopes_disabled():
        event.live = False
        event.save()

    draft_urls = [
        reverse('eventyay_common:organizer.events', kwargs={'organizer': organizer.slug}) + '?status=draft',
        reverse('eventyay_common:events') + '?status=draft',
        reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug}) + '?refresh=1',
        reverse('eventyay_admin:admin.events') + '?status=draft',
    ]
    for idx, url in enumerate(draft_urls):
        active_client = admin_client if idx == 3 else organizer_client
        response = active_client.get(url)
        assert response.status_code == 200
        tbody_text = ''.join(t.get_text() for t in BeautifulSoup(response.content, 'html.parser').select('tbody'))
        assert str(event.name) in tbody_text
        assert 'Draft' in tbody_text
        assert 'Published' not in tbody_text
        assert 'Tickets on sale' not in tbody_text
