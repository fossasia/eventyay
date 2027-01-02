import shutil
import subprocess
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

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


@override_settings(SITE_URL='https://testserver', COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False)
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
    assert soup.select_one('.home-metric-filter button[aria-pressed=true]')['value'] == 'all'
    assert not soup.select_one('.home-team-label')
    filtered = organizer_client.get(home_url(event), {'metric': 'revenue', 'range': '7'})
    filtered_soup = BeautifulSoup(filtered.content, 'html.parser')
    assert filtered_soup.select_one('.home-metric-filter button[aria-pressed=true]')['value'] == 'revenue'
    assert filtered_soup.select_one('.home-range-filter button[aria-pressed=true]')['value'] == '7'
    assert filtered_soup.select_one('.home-range-filter input[name=metric]')['value'] == 'revenue'
    assert len(filtered_soup.select('.home-analytics-grid .td-analytics-card')) == 1
    assert filtered_soup.select_one('.home-analytics-green')
    assert soup.select_one('[data-home-scroll="-1"]')
    assert soup.select_one('[data-home-scroll="1"]')
    nav_labels = {str(item['label']) for item in response.context['nav_items']}
    assert nav_labels.isdisjoint(
        {
            'Dashboard',
            'Tickets',
            'Talks & Speakers',
            'Schedule',
            'Video',
            'Ticket reports',
            'Users & roles',
            'Billing settings',
        }
    )
    assert {'Event settings', 'Event status'} <= nav_labels
    settings_nav = next(item for item in response.context['nav_items'] if str(item['label']) == 'Event settings')
    assert {'General', 'Plugins', 'API'} <= {str(item['label']) for item in settings_nav['children']}
    assert not soup.select('[data-lazy-id="attendees-ordered"]')
    # The component header/card is itself the navigation link, not a nested anchor.
    for card in response.context['home_dashboard']['components']:
        element = soup.select_one(f'.home-component-grid .home-module-{card["icon"]}')
        assert element is not None
        if card['url']:
            assert element.name == 'a' and element['href'] == card['url']
            assert element.select_one('.td-kpi-label').get_text(strip=True) == str(card['label'])
            assert not element.select('a')
        else:
            assert element.name == 'article'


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
def test_home_ticket_product_mix_accounts_for_remaining_products(organizer_client, event):
    with scope(event=event, organizer=event.organizer):
        order = Order.objects.create(
            event=event,
            email='mix@example.org',
            total=Decimal('70'),
            status=Order.STATUS_PAID,
            expires=now() + timedelta(days=1),
        )
        for index in range(7):
            product = Product.objects.create(event=event, name=f'Product {index}', default_price=Decimal('10'))
            OrderPosition.objects.create(order=order, product=product, price=Decimal('10'), positionid=index + 1)

    response = organizer_client.get(home_url(event), {'metric': 'products', 'range': '7'})
    assert response.status_code == 200
    analytics = response.context['home_dashboard']['analytics']
    assert analytics['product_mix_total'] == 7
    rows = analytics['product_mix']
    assert len(rows) == 6
    assert [str(row['label']) for row in rows[:5]] == [f'Product {index}' for index in range(5)]
    assert all(row['value'] == 1 and row['share'] == '14%' for row in rows[:5])
    assert str(rows[-1]['label']) == 'Other'
    assert rows[-1]['value'] == 2
    assert rows[-1]['share'] == '29%'
    assert sum(row['value'] for row in rows) == analytics['product_mix_total']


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
    cfp = next(
        step for step in response.context['home_dashboard']['workflow'] if str(step['label']) == 'Call for Proposals'
    )
    assert cfp['url'] != event.orga_urls.cfp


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
    assert summary['show_team_members']
    assert len(summary['team_rows']) == 6
    assert all(row['member_count'] == 0 for row in summary['team_rows'])
    soup = BeautifulSoup(response.content, 'html.parser')
    assert len(soup.select('.home-teams-table tbody tr')) == 6
    assert soup.select_one('.home-milestone-status')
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
    summary = response.context['home_dashboard']
    assert not summary['show_team_members']
    assert all('member_count' not in row for row in summary['team_rows'])
    assert 'Attendees ordered' not in kpis(response)
    assert 'Revenue' not in kpis(response)
    assert 'orders_trend' not in response.context['home_dashboard']['analytics']
    assert not any(log.action_type == 'eventyay.order.changed' for log in response.context['logs'])


@override_settings(SITE_URL='https://testserver')
def test_home_schedule_actions_and_cfp_link_for_non_admin_organizer(organizer_client, event, team, user):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    with scope(event=event):
        event.settings.set('create_for', 'all')
        event.cfp.deadline = now() + timedelta(days=4)
        event.cfp.save(update_fields=['deadline'])
        Submission.objects.create(
            event=event,
            submission_type=event.submission_types.first(),
            title='Accepted unscheduled',
            state=SubmissionStates.ACCEPTED,
        )
    assert not user.is_staff
    response = organizer_client.get(home_url(event))
    assert response.status_code == 200
    summary = response.context['home_dashboard']
    action = next(item for item in summary['actions'] if str(item['label']) == 'Accepted sessions not scheduled')
    assert action['count'] == 1
    assert action['url'] == event.orga_urls.schedule
    cfp_step = next(step for step in summary['workflow'] if str(step['label']) == 'Call for Proposals')
    assert cfp_step['url'] == event.orga_urls.cfp
    milestone = next(item for item in summary['milestones'] if str(item['label']) == 'Call for Proposals closes')
    assert milestone['url'] == event.orga_urls.cfp


def test_home_chart_breaks_nonconsecutive_days():
    from eventyay.eventyay_common.event_dashboard import chart_series

    rows = [
        {'day': date(2026, 12, 2), 'value': 3},
        {'day': date(2026, 12, 3), 'value': 5},
        {'day': date(2026, 12, 8), 'value': 7},
    ]
    chart = chart_series(rows, 'value', start=date(2026, 12, 1), end=date(2026, 12, 10))
    assert chart['first'] == date(2026, 12, 1)
    assert chart['last'] == date(2026, 12, 10)
    assert chart['total'] == 15
    assert chart['values'] == [(row['day'], row['value']) for row in rows]
    assert [(point['day'], point['value']) for point in chart['points']] == chart['values']
    assert len(chart['points']) == 3  # No fabricated points on missing calendar days.
    assert len(chart['areas']) == 1  # Two consecutive days, plus one isolated observation.
    assert chart['points'][2]['x'] not in chart['areas'][0]['line']
    assert chart['areas'][0]['fill'].endswith('Z')
    assert ' C ' in chart['areas'][0]['line']


@override_settings(SITE_URL='https://testserver')
def test_home_mobile_workflow_keeps_labels_visible_without_changing_talks(
    organizer_client,
    event,
    team,
    tmp_path,
):
    browser = shutil.which('google-chrome') or shutil.which('chromium') or shutil.which('chrome.exe')
    if browser is None:
        pytest.skip('Chrome or Chromium is required for the responsive workflow browser test')

    event.plugins = 'socialmedia,teamshifts,exhibition,eventyay.plugins.badges'
    event.save(update_fields=['plugins'])
    team.can_change_submissions = True
    team.can_video_manage_content = True
    team.save(update_fields=['can_change_submissions', 'can_video_manage_content'])
    event.settings.set('create_for', 'all')
    with scope(event=event, organizer=event.organizer):
        Submission.objects.create(
            event=event,
            submission_type=event.submission_types.first(),
            title='Awaiting speaker confirmation',
            state=SubmissionStates.ACCEPTED,
        )
        product = Product.objects.create(event=event, name='Admission', default_price=Decimal('20'), admission=True)
        for i, status in enumerate((Order.STATUS_PENDING, Order.STATUS_PAID, Order.STATUS_PAID)):
            order = Order.objects.create(
                event=event,
                email='preview@example.org',
                total=Decimal('20'),
                status=status,
                require_approval=status == Order.STATUS_PENDING,
                datetime=now() - timedelta(days=2 - i),
                expires=now() + timedelta(days=1),
            )
            OrderPosition.objects.create(order=order, product=product, price=Decimal('20'), positionid=1)
    home_response = organizer_client.get(home_url(event))
    talks_response = organizer_client.get(
        reverse('orga:event.dashboard', kwargs={'organizer': event.organizer.slug, 'event': event.slug})
    )
    assert home_response.status_code == talks_response.status_code == 200
    home_soup = BeautifulSoup(home_response.content, 'html.parser')
    talks_soup = BeautifulSoup(talks_response.content, 'html.parser')
    home_timeline = home_soup.select_one('.home-event-dashboard .home-dashboard-workflow')
    talks_timeline = talks_soup.select_one('.dashboard-timeline-container')
    assert home_timeline and talks_timeline
    assert not talks_soup.select_one('.home-event-dashboard')

    stylesheet = Path(__file__).resolve().parents[2] / 'eventyay/static/eventyay-common/css/common_dashboard.css'
    scroll_script = stylesheet.parents[1] / 'js/home-dashboard-scroll.js'
    for name, timeline, soup in [('home', home_timeline, home_soup), ('talks', talks_timeline, talks_soup)]:
        wrapper = 'home-event-dashboard' if name == 'home' else 'modern-dashboard'
        meta = str(soup.select_one('.home-dashboard-header')) if name == 'home' else ''
        if name == 'home':
            section_ids = (
                'home-actions',
                'home-kpis',
                'home-components',
                'home-milestones',
                'home-teams',
                'home-analytics',
                'home-activity',
            )
            cards = ''.join(str(soup.select_one(f'.td-section[aria-labelledby="{key}"]')) for key in section_ids)
        else:
            cards = ''.join(
                str(soup.select_one(selector) or '')
                for selector in (
                    '.td-section[aria-labelledby="td-attention-title"]',
                    '.td-section[aria-labelledby="td-overview-title"]',
                )
            )
        (tmp_path / f'{name}.html').write_text(
            f'<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="{stylesheet.as_uri()}">'
            f'<div class="{wrapper}"><div class="td-dashboard">{meta}{timeline}{cards}</div></div>'
            + (f'<script src="{scroll_script.as_uri()}"></script>' if name == 'home' else ''),
            encoding='utf-8',
        )
    harness = tmp_path / 'index.html'
    harness.write_text(
        """<!doctype html><iframe id="home" src="home.html" width="390" height="667"></iframe>
        <iframe id="talks" src="talks.html" width="390" height="667"></iframe>
        <iframe id="homeWide" src="home.html" width="1400" height="900"></iframe>
        <script>
        window.addEventListener('load', () => {
            const home = document.querySelector('#home').contentDocument;
            const talks = document.querySelector('#talks').contentDocument;
            const wide = document.querySelector('#homeWide').contentDocument;
            const homeGrid = home.querySelector('.dashboard-timeline');
            const talksGrid = talks.querySelector('.dashboard-timeline');
            const labels = [...home.querySelectorAll('.timeline-step-label, .timeline-step-summary')];
            const readable = labels.length === 12 && labels.every(label => {
                const rect = label.getBoundingClientRect();
                const styles = home.defaultView.getComputedStyle(label);
                return rect.width > 1 && rect.height > 1 && styles.position !== 'absolute' &&
                    rect.left >= 0 && rect.right <= home.documentElement.clientWidth;
            });
            const homeStyle = home.defaultView.getComputedStyle(homeGrid);
            const talksStyle = talks.defaultView.getComputedStyle(talksGrid);
            const talksLabels = [...talks.querySelectorAll('.timeline-step-label')];
            const talksCompact = talksStyle.display === 'flex' && talksLabels.length > 0 &&
                talksLabels.every(label => talks.defaultView.getComputedStyle(label).position === 'absolute');
            const homeDanger = home.querySelector('.td-action-danger');
            const talksDanger = talks.querySelector('.td-action-danger');
            const homeColor = home.defaultView.getComputedStyle;
            const talksColor = talks.defaultView.getComputedStyle;
            const purple = home.querySelector('.td-kpi-grid .td-kpi-purple');
            const ticket = home.querySelector('.home-module-ticket');
            const talk = home.querySelector('.home-module-comments');
            const severityMatches = homeDanger && talksDanger &&
                homeColor(homeDanger).borderTopColor === talksColor(talksDanger).borderTopColor &&
                homeColor(homeDanger.querySelector('.td-action-btn')).backgroundColor ===
                    talksColor(talksDanger.querySelector('.td-action-btn')).backgroundColor;
            const paletteVisible = purple && ticket && talk &&
                [purple, ticket, talk].every(card => homeColor(card).backgroundImage !== 'none') &&
                homeColor(ticket).borderTopColor !== homeColor(talk).borderTopColor;
            const homeSections = [...home.querySelectorAll('.td-section[aria-labelledby]')];
            const boxed = homeSections.length === 8 && homeSections.every(section => {
                const header = section.querySelector('.td-section-heading');
                const bounds = section.getBoundingClientRect();
                return header && homeColor(section).borderTopWidth === '1px' &&
                    homeColor(section).borderTopStyle === 'solid' &&
                    homeColor(header).borderBottomWidth === '1px' &&
                    homeColor(header).backgroundColor !== 'rgba(0, 0, 0, 0)' &&
                    bounds.left >= 0 && bounds.right <= home.documentElement.clientWidth;
            });
            const homeHeader = home.querySelector('[aria-labelledby="home-kpis"] .td-section-heading');
            const talksHeader = talks.querySelector('[aria-labelledby="td-overview-title"] .td-section-heading');
            const sharedHeader = homeHeader && talksHeader &&
                homeColor(homeHeader).backgroundColor === talksColor(talksHeader).backgroundColor;
            const publicUrl = home.querySelector('#home-public-url').getBoundingClientRect();
            const copyButton = home.querySelector('[data-clipboard-target="#home-public-url"]').getBoundingClientRect();
            const copyFits = publicUrl.width >= 180 && publicUrl.left >= 0 &&
                publicUrl.right <= copyButton.left && copyButton.right <= home.documentElement.clientWidth;
            const actions = [...wide.querySelectorAll('.home-action-grid > .td-action-card')];
            const actionShape = actions.length >= 2 && actions.every(card => {
                const bounds = card.getBoundingClientRect();
                const header = card.querySelector('.td-action-header');
                return bounds.width >= 200 && bounds.width <= 241 && bounds.height >= 160 &&
                    wide.defaultView.getComputedStyle(header).flexDirection === 'column' &&
                    card.querySelector('.td-action-count').parentElement === card;
            });
            const components = home.querySelector('.home-component-grid');
            const cards = [...components.querySelectorAll('.td-kpi-card')];
            const firstCard = cards[0].getBoundingClientRect();
            const equalCards = cards.length > 1 && cards.every(card => {
                const bounds = card.getBoundingClientRect();
                return Math.abs(bounds.width - firstCard.width) <= 1 &&
                    Math.abs(bounds.height - firstCard.height) <= 1;
            });
            const controls = home.querySelector('.home-component-scroll-controls');
            const previous = controls.querySelector('[data-home-scroll="-1"]');
            const next = controls.querySelector('[data-home-scroll="1"]');
            const initialControls = !controls.hidden && previous.disabled && !next.disabled;
            const originalMatchMedia = home.defaultView.matchMedia;
            home.defaultView.matchMedia = () => ({matches: true});
            next.click();
            components.dispatchEvent(new home.defaultView.Event('scroll'));
            const advanced = Math.abs(components.scrollLeft) > 0 && !previous.disabled;
            components.scrollLeft = components.scrollWidth;
            components.dispatchEvent(new home.defaultView.Event('scroll'));
            const reachedEnd = next.disabled;
            previous.click();
            components.dispatchEvent(new home.defaultView.Event('scroll'));
            const movedBack = !next.disabled;
            home.defaultView.matchMedia = originalMatchMedia;
            const scrollable = initialControls && advanced && reachedEnd && movedBack &&
                components.scrollWidth > components.clientWidth &&
                homeColor(components).overflowX === 'auto' &&
                cards.some(card => card.tagName === 'A' && card.matches('.home-component-card-link'));
            const wideCards = [...wide.querySelectorAll('.home-component-grid .td-kpi-card')];
            const wideFirst = wideCards[0].getBoundingClientRect();
            const wideGrid = wide.querySelector('.home-component-grid');
            const wideEqual = wideCards.length >= 6 && wideCards.some(c => c.matches(".home-module-check-square-o")) &&
                wideCards.some(c => c.matches(".home-module-id-card-o")) &&
                wideGrid.scrollWidth > wideGrid.clientWidth &&
                wide.defaultView.getComputedStyle(wideGrid).overflowX === 'auto' && wideCards.every(card => {
                const rect = card.getBoundingClientRect();
                return Math.abs(rect.width - wideFirst.width) <= 1 && Math.abs(rect.height - wideFirst.height) <= 1;
            });
            const chartWraps = [...home.querySelectorAll('.td-analytics-chart-wrap')];
            const metricFilter = home.querySelector('.home-metric-filter .td-analytics-scope-btn.is-active');
            const chartsReadable = metricFilter && chartWraps.length === 2 && chartWraps.every(wrap => {
                const dates = wrap.querySelector('.home-chart-dates');
                const details = wrap.querySelector('details');
                const bounds = wrap.getBoundingClientRect();
                return dates && details && wrap.querySelector('.home-daily-chart path') &&
                    details.getBoundingClientRect().bottom <= bounds.bottom &&
                    dates.getBoundingClientRect().bottom <= bounds.bottom &&
                    homeColor(wrap).overflow === 'visible';
            });
            const statusPills = [...home.querySelectorAll('.home-status-pill')];
            const filters = home.querySelector('.home-range-filter .td-analytics-global-filter');
            const activeFilter = filters && filters.querySelector('.td-analytics-scope-btn.is-active');
            const milestone = home.querySelector('.home-milestone-status');
            const analyticsHeader = home.querySelector('.home-analytics-grid .td-analytics-card-header');
            const sharedFilterAndTable = activeFilter && activeFilter.getAttribute('aria-pressed') === 'true' &&
                milestone && parseFloat(homeColor(milestone).fontSize) >= 12 &&
                analyticsHeader && homeColor(analyticsHeader).borderTopWidth === '0px';
            const readableStatus = statusPills.length === 2 &&
                statusPills.every(pill => parseFloat(homeColor(pill).fontSize) >= 13);
            document.body.textContent = readable && severityMatches && paletteVisible && boxed && sharedHeader &&
                actionShape && equalCards && wideEqual && scrollable && readableStatus && chartsReadable &&
                sharedFilterAndTable &&
                copyFits &&
                homeStyle.display === 'grid' &&
                homeStyle.gridTemplateColumns.split(' ').length === 3 && talksCompact
                ? 'Home mobile readable, Talks compact' : 'Responsive workflow failure';
        });
        </script>""",
        encoding='utf-8',
    )
    result = subprocess.run(
        [
            browser,
            '--headless',
            '--disable-dev-shm-usage',
            '--allow-file-access-from-files',
            f'--user-data-dir={tmp_path / "chrome"}',
            '--dump-dom',
            harness.as_uri(),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert '<body>Home mobile readable, Talks compact</body>' in result.stdout, result.stdout
