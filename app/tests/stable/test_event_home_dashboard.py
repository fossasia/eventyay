from datetime import timedelta
from decimal import Decimal

import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from eventyay.base.models import (
    Event,
    Order,
    OrderPosition,
    Product,
    SubEvent,
    Submission,
    SubmissionStates,
    Team,
    Track,
)


pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures('allow_all_entitlements')]


def home_url(event):
    return reverse('eventyay_common:event.index', kwargs={'organizer': event.organizer.slug, 'event': event.slug})


def kpis(response):
    return {str(metric['label']): metric['value'] for metric in response.context['home_dashboard']['kpis']}


@override_settings(SITE_URL='https://testserver')
def test_home_uses_shared_dashboard_sections_and_navigation(organizer_client, event):
    response = organizer_client.get(home_url(event))
    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    assert soup.select_one('link[href$="eventyay-common/css/common_dashboard.css"]')
    assert len(soup.select('.dashboard-timeline .timeline-step')) == 6
    assert all(step.get_text(strip=True) for step in soup.select('.timeline-step-summary'))
    assert soup.select_one('#home-public-url')['value'].startswith('https://testserver/')
    assert soup.select_one('#home-public-url')['value'].endswith(f'/{event.organizer.slug}/{event.slug}/')
    assert soup.select_one('[data-clipboard-target="#home-public-url"]')
    assert soup.select_one('#home-actions')
    assert soup.select_one('#home-kpis')
    assert soup.select_one('#home-activity')
    assert soup.select_one('#home-milestones')
    assert soup.select_one('#home-analytics')
    assert soup.select_one('.home-event-dashboard')
    assert soup.select_one('.home-component-grid')
    assert soup.select_one('.home-range-filter button[aria-pressed=true]')['value'] == '30'
    nav_labels = {str(item['label']) for item in response.context['nav_items']}
    assert {'Ticket reports', 'Users & roles', 'Billing settings'} <= nav_labels
    assert not soup.select('[data-lazy-id="attendees-ordered"]')
    assert any(item.get('active') and str(item['label']) == 'Dashboard' for item in response.context['nav_items'])


@override_settings(SITE_URL='https://testserver')
def test_home_ticket_data_scopes_selected_subevent_and_date_range(organizer_client, event):
    with scope(event=event, organizer=event.organizer):
        event.has_subevents = True
        event.save(update_fields=['has_subevents'])
        first = SubEvent.objects.create(event=event, name='First', date_from=event.date_from, date_to=event.date_to)
        second = SubEvent.objects.create(
            event=event,
            name='Second',
            date_from=event.date_from + timedelta(days=3),
            date_to=event.date_to + timedelta(days=3),
        )
        ticket = Product.objects.create(event=event, name='Admission', default_price=Decimal('20'), admission=True)
        addon = Product.objects.create(event=event, name='Swag', default_price=Decimal('5'), admission=False)
        paid = Order.objects.create(
            event=event,
            email='one@example.org',
            total=Decimal('45'),
            status=Order.STATUS_PAID,
            datetime=now() - timedelta(days=10),
            expires=now() + timedelta(days=1),
        )
        OrderPosition.objects.create(order=paid, product=ticket, subevent=first, price=Decimal('20'), positionid=1)
        OrderPosition.objects.create(order=paid, product=ticket, subevent=second, price=Decimal('20'), positionid=2)
        OrderPosition.objects.create(order=paid, product=addon, subevent=first, price=Decimal('5'), positionid=3)
        pending = Order.objects.create(
            event=event,
            email='two@example.org',
            total=Decimal('20'),
            status=Order.STATUS_PENDING,
            require_approval=True,
            expires=now() + timedelta(days=1),
        )
        OrderPosition.objects.create(order=pending, product=ticket, subevent=first, price=Decimal('20'))
    response = organizer_client.get(home_url(event), {'subevent': first.pk, 'range': '7'})
    assert response.status_code == 200
    values = kpis(response)
    assert values['Attendees ordered'] == 2
    assert values['Attendees paid'] == 1
    assert values['Revenue'] == '25.00 USD'
    summary = response.context['home_dashboard']
    assert summary['analytics']['orders_trend']['total'] == 1
    assert summary['analytics']['product_mix'][0]['arc'] == '100.00000 0.00000'
    assert summary['analytics']['revenue_trend']['total'] == '0.00 USD'
    assert any(item['count'] == 1 and 'status=pa' in item['url'] for item in summary['actions'])
    response_all = organizer_client.get(home_url(event), {'subevent': first.pk, 'range': 'all'})
    assert response_all.context['home_dashboard']['analytics']['orders_trend']['total'] == 2
    assert response_all.context['home_dashboard']['analytics']['revenue_trend']['total'] == '25.00 USD'


@override_settings(SITE_URL='https://testserver')
def test_talk_only_member_has_no_ticket_data_and_track_scoped_counts(client, user, event):
    with scope(event=event, organizer=event.organizer):
        event.settings.set('create_for', 'all')
        team = Team.objects.create(organizer=event.organizer, name='Talk', all_events=True, can_change_submissions=True)
        team.members.add(user)
        allowed = Track.objects.create(event=event, name='Allowed', color='#000000')
        restricted = Track.objects.create(event=event, name='Restricted', color='#ffffff')
        team.limit_tracks.add(allowed)
        for track in (allowed, restricted):
            Submission.objects.create(
                event=event,
                submission_type=event.submission_types.first(),
                track=track,
                title=f'Talk in {track.name}',
                state=SubmissionStates.CONFIRMED,
            )
        Product.objects.create(event=event, name='Hidden ticket', default_price=Decimal('50'))
    client.force_login(user)
    response = client.get(home_url(event))
    assert response.status_code == 200
    values = kpis(response)
    assert values['Confirmed sessions'] == 1
    assert 'Attendees ordered' not in values
    assert 'Revenue' not in values
    assert 'orders_trend' not in response.context['home_dashboard']['analytics']
    assert (
        reverse('control:event.index', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
        not in response.content.decode()
    )
    assert 'Hidden ticket' not in response.content.decode()


@override_settings(SITE_URL='https://testserver')
def test_home_scopes_metrics_to_event_and_limit_team_badges(organizer_client, event):
    with scopes_disabled():
        other = Event.objects.create(
            organizer=event.organizer,
            slug='other-home',
            name='Other event',
            date_from=event.date_from,
            date_to=event.date_to,
            currency='USD',
        )
        Product.objects.create(event=other, name='Unrelated ticket', default_price=Decimal('300'))
        for i in range(8):
            Team.objects.create(organizer=event.organizer, name=f'Additional team {i}', all_events=True)
    response = organizer_client.get(home_url(event))
    assert response.status_code == 200
    summary = response.context['home_dashboard']
    assert len(summary['teams']) == 6
    assert summary['more_teams'] == 3
    assert 'Unrelated ticket' not in response.content.decode()
    assert kpis(response)['Attendees ordered'] == 0


@override_settings(SITE_URL='https://testserver')
def test_home_past_status_consistent(organizer_client, event):
    event.date_from = now() - timedelta(days=2)
    event.date_to = now() - timedelta(days=1)
    event.save(update_fields=['date_from', 'date_to'])
    response = organizer_client.get(home_url(event))
    assert response.status_code == 200
    assert response.context['home_dashboard']['status'] == 'Past'
    assert kpis(response)['Event status'] == 'Past'


@override_settings(SITE_URL='https://testserver')
def test_enabled_optional_modules_have_real_metrics_and_links(organizer_client, event):
    from django.apps import apps

    with scope(event=event, organizer=event.organizer):
        event.plugins = 'socialmedia,teamshifts,exhibition,eventyay.plugins.badges'
        event.save(update_fields=['plugins'])
        apps.get_model('socialmedia', 'SocialMediaPost').objects.create(
            event=event,
            post_type='custom',
            status='failed',
            scheduled_at=now(),
            post_text='Test post',
            offset_days=0,
        )
        apps.get_model('teamshifts', 'Shift').objects.create(
            event=event,
            name='Registration',
            start_time=event.date_from,
            end_time=event.date_from + timedelta(hours=2),
        )
        apps.get_model('exhibition', 'ExhibitorInfo').objects.create(
            event=event,
            name='Test exhibitor',
            is_exhibitor=True,
            booth_number='A1',
        )
    response = organizer_client.get(home_url(event))
    assert response.status_code == 200
    summary = response.context['home_dashboard']
    cards = {str(card['label']): card for card in summary['components']}
    assert dict(cards['Social Media']['metrics'])['Failed posts'] == 1
    assert dict(cards['TeamShifts']['metrics'])['Scheduled shifts'] == 1
    assert dict(cards['Exhibitors & Sponsors']['metrics'])['Exhibitors'] == 1
    assert cards['Badges']['url'].endswith('/badges/')
    assert any(
        str(action['label']) == 'Failed social posts' and action['url'].endswith('/log/')
        for action in summary['actions']
    )
    assert all(card['url'] != '#' for card in cards.values())


@override_settings(SITE_URL='https://testserver')
def test_ticket_settings_without_order_access_cannot_see_order_totals(client, user, event):
    with scope(event=event, organizer=event.organizer):
        team = Team.objects.create(
            organizer=event.organizer,
            name='Settings only',
            all_events=True,
            can_change_event_settings=True,
        )
        team.members.add(user)
        order = Order.objects.create(
            event=event,
            email='hidden@example.org',
            total=Decimal('99'),
            status=Order.STATUS_PAID,
            expires=now() + timedelta(days=1),
        )
        order.log_action('eventyay.order.changed', data={'reason': 'private order information'})
    client.force_login(user)
    response = client.get(home_url(event))
    assert response.status_code == 200
    assert 'Attendees ordered' not in kpis(response)
    assert 'Revenue' not in kpis(response)
    assert 'orders_trend' not in response.context['home_dashboard']['analytics']
    assert not any(log.action_type == 'eventyay.order.changed' for log in response.context['logs'])
