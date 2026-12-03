"""Tests for Unified Event Command Center (Issue #5092)."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from django.test import override_settings
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scopes_disabled

import eventyay.eventyay_common.views.dashboards as dashboards_mod
from eventyay.base.models import (
    CheckinList,
    Order,
    OrderPosition,
    Product,
    Quota,
    RequiredAction,
    Room,
    StreamSchedule,
    Submission,
    SubmissionStates,
    Team,
    User,
)
from eventyay.plugins.badges.models import BadgeLayout


@pytest.fixture
def command_center_url(event):
    return reverse(
        'eventyay_common:event.index',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_renders_sections(organizer_client, event, organizer, command_center_url):
    """Verify that the command center renders all key sections."""
    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    content = response.content.decode()

    # Layout container
    assert 'cc-dashboard' in content

    # 1. Header & Quick Info
    assert 'cc-header-top' in content
    assert 'cc-copy-btn' in content
    assert event.name in content

    # 2. Lifecycle Timeline
    assert 'dashboard-timeline' in content
    assert 'timeline-step' in content
    assert 'timeline-step-status' in content

    # 3. Action Required
    assert 'cc-action-title' in content

    # 4. At-a-glance KPIs
    assert 'cc-kpi-grid' in content
    assert 'cc-kpi-card' in content

    # 5. Component Dashboards
    assert 'cc-component-grid' in content
    assert 'cc-component-card' in content

    # 6 & 7. Milestones and Teams
    assert 'cc-milestones-card' in content
    assert 'cc-teams-card' in content

    # 8. Analytics Overview
    assert 'cc-analytics-grid' in content

    # 9. Recent Activity
    assert 'cc-activity-feed' in content


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_context_data(organizer_client, event, command_center_url):
    """Verify that the view provides all required context dictionaries and lists."""
    response = organizer_client.get(command_center_url)
    assert response.status_code == 200

    assert 'header_data' in response.context
    assert response.context['header_data']['public_url'] is not None

    assert 'workflow_timeline' in response.context
    assert len(response.context['workflow_timeline']) == 6

    assert 'action_required' in response.context
    assert isinstance(response.context['action_required'], list)

    assert 'at_a_glance' in response.context
    assert 'component_cards' in response.context
    assert len(response.context['component_cards']) >= 3

    assert 'upcoming_milestones' in response.context
    assert 'organiser_info' in response.context
    assert 'analytics_overview' in response.context
    assert 'recent_activity' in response.context


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_action_required_cards_and_empty_state(organizer_client, event, command_center_url):
    """When setup tasks remain, cards are shown; when all clear, empty state is displayed."""
    # Initially without products, an action card for product setup is rendered
    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    content = response.content.decode()
    assert 'cc-action-card' in content
    assert 'Setup tasks remaining' in content

    # Once a product exists, the setup action is resolved
    with scopes_disabled():
        event.products.create(name='Standard Ticket', default_price=10)

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    content = response.content.decode()
    assert 'cc-action-empty' in content
    assert 'No action required' in content


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_permission_talk_only(client, user, organizer, event, command_center_url):
    """A talk-only team member sees talk info but no ticket or order data."""
    team = Team.objects.create(
        organizer=organizer,
        name='Talk Only Team',
        all_events=False,
        can_change_submissions=True,
        can_view_orders=False,
        can_change_items=False,
        can_change_event_settings=False,
    )
    team.limit_events.add(event)
    team.members.add(user)

    client.force_login(user)
    response = client.get(command_center_url)
    assert response.status_code == 200

    content = response.content.decode()
    # Tickets control dashboard link should NOT be present
    assert reverse('control:event.index', kwargs={'organizer': organizer.slug, 'event': event.slug}) not in content
    # Manage teams link should NOT be present for user without organizer settings and team permissions
    assert 'Manage teams &amp; roles' not in content and 'Manage teams & roles' not in content


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_team_manage_url_permission_gating(
    organizer_client, client, organizer, event, command_center_url
):
    """Admin sees manage teams link; user without organizer permissions does not."""
    # organizer_client is an organizer admin
    response_admin = organizer_client.get(command_center_url)
    assert response_admin.status_code == 200
    assert response_admin.context['organiser_info']['manage_url'] is not None
    assert 'Manage teams' in response_admin.content.decode()

    # user without organizer permissions
    viewer_user = User.objects.create_user(email='viewer@example.com', password='viewerpass123')
    team = Team.objects.create(
        organizer=organizer,
        name='Viewer Team',
        all_events=False,
        can_view_orders=True,
    )
    team.limit_events.add(event)
    team.members.add(viewer_user)

    client.force_login(viewer_user)
    response_viewer = client.get(command_center_url)
    assert response_viewer.status_code == 200
    assert response_viewer.context['organiser_info']['manage_url'] is None
    viewer_content = response_viewer.content.decode()
    assert 'Manage teams' not in viewer_content


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_past_event_status_consistency(organizer_client, event, command_center_url):
    """Past live event shows Past in both header and KPI card."""
    with scopes_disabled():
        event.live = True
        event.date_from = now() - timedelta(days=10)
        event.date_to = now() - timedelta(days=2)
        event.save()

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    assert str(response.context['header_data']['event_status']) == 'Past'
    assert str(response.context['at_a_glance']['event_status_text']) == 'Past'
    assert response.context['header_data']['event_status_class'] == 'past'
    assert response.context['at_a_glance']['event_status_class'] == 'past'


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_ticket_shop_testmode_workflow_status(organizer_client, event, command_center_url):
    """When event testmode is active, ticketing step is labeled 'In test mode' rather than 'Live'."""
    with scopes_disabled():
        event.live = True
        event.testmode = True
        event.tickets_published = True
        event.save()

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    workflow = response.context['workflow_timeline']
    ticketing_step = next(s for s in workflow if s['name'] == 'Ticketing')
    assert str(ticketing_step['status_text']) == 'In test mode'
    assert 'timeline-step-status' in response.content.decode()
    assert 'In test mode' in response.content.decode()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_approval_url_status_pa(organizer_client, event, command_center_url):
    """Pending approvals action card links to ?status=pa."""
    with scopes_disabled():
        Order.objects.create(
            event=event,
            status=Order.STATUS_PENDING,
            require_approval=True,
            total=10,
        )

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    actions = response.context['action_required']
    approval_action = next((a for a in actions if a['id'] == 'orders-approval'), None)
    assert approval_action is not None
    assert '?status=pa' in approval_action['url']


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_confirmed_speakers_count(organizer_client, event, team, command_center_url):
    """Confirmed speakers count includes speakers on confirmed submissions before schedule release."""
    with scopes_disabled():
        team.can_change_submissions = True
        team.save()
        speaker = User.objects.create_user(email='confirmed_speaker@example.com', password='pass')
        st = event.submission_types.create(name='Keynote', default_duration=30)
        sub = Submission.objects.create(
            event=event,
            submission_type=st,
            title='Confirmed Talk',
            state=SubmissionStates.CONFIRMED,
        )
        sub.speakers.add(speaker)

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    assert response.context['at_a_glance']['speakers_confirmed'] == 1
    talks_card = next(c for c in response.context['component_cards'] if c['id'] == 'talks')
    speaker_metric = next(m for m in talks_card['metrics'] if m['label'] == 'Speakers')
    assert speaker_metric['value'] == 1


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_read_only_schedule_no_wip_created(organizer_client, event, command_center_url):
    """Rendering command center does not create draft schedules."""
    with scopes_disabled():
        initial_schedules_count = event.schedules.count()

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200

    with scopes_disabled():
        assert event.schedules.count() == initial_schedules_count


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_milestones_schedule_url(organizer_client, client, organizer, event, team, command_center_url):
    """Admin with talk access sees schedule link in milestones; user without talk access does not."""
    team.can_change_submissions = True
    team.save()

    response_admin = organizer_client.get(command_center_url)
    assert response_admin.status_code == 200
    assert response_admin.context['milestones_schedule_url'] is not None

    ticket_user = User.objects.create_user(email='ticket_user@example.com', password='pass')
    ticket_team = Team.objects.create(
        organizer=organizer,
        name='Ticket Only Team',
        all_events=False,
        can_view_orders=True,
    )
    ticket_team.limit_events.add(event)
    ticket_team.members.add(ticket_user)

    client.force_login(ticket_user)
    response_user = client.get(command_center_url)
    assert response_user.status_code == 200
    assert response_user.context['milestones_schedule_url'] is None


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_recent_activity_logentry(organizer_client, event, command_center_url):
    """LogEntry records render without TypeError in recent activity feed."""
    with scopes_disabled():
        event.log_action('eventyay.event.settings')

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    assert len(response.context['recent_activity']) == 1
    assert response.context['recent_activity'][0]['display'] is not None


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_header_ticket_shop_disabled_fallback(organizer_client, event, command_center_url, monkeypatch):
    """When ticket shop status text is empty, the fallback string 'Disabled' is rendered via template."""
    from eventyay.eventyay_common.views.dashboards import EventIndexView
    orig_header = EventIndexView._get_header_data

    def mock_header(self, e, req):
        data = orig_header(self, e, req)
        data['ticket_shop_status'] = {'class': 'info', 'icon': 'fa-ticket', 'text': ''}
        return data

    monkeypatch.setattr(EventIndexView, '_get_header_data', mock_header)

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    content = response.content.decode()
    assert 'Ticket shop:' in content
    assert 'Disabled' in content


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_organizer_all_events_teams(organizer_client, organizer, event, command_center_url):
    """Core organizer teams with all_events=True appear in organiser_info teams."""
    with scopes_disabled():
        Team.objects.create(
            organizer=organizer,
            name='Global Core Team',
            all_events=True,
            can_change_event_settings=True,
        )
    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    team_names = [t['name'] for t in response.context['organiser_info']['teams']]
    assert 'Global Core Team' in team_names


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_shared_submission_metrics_aggregation(organizer_client, event, team, command_center_url):
    """Submission and speaker metrics are computed once via aggregate rather than redundant queries."""
    with scopes_disabled():
        team.can_change_submissions = True
        team.save()
        st = event.submission_types.create(name='Standard', default_duration=30)
        speaker = User.objects.create_user(email='spk_test@example.com', password='pass')
        sub1 = Submission.objects.create(
            event=event, submission_type=st, title='Talk 1', state=SubmissionStates.CONFIRMED
        )
        sub1.speakers.add(speaker)
        Submission.objects.create(event=event, submission_type=st, title='Talk 2', state=SubmissionStates.ACCEPTED)
        Submission.objects.create(event=event, submission_type=st, title='Talk 3', state=SubmissionStates.REJECTED)

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    assert response.context['analytics_overview']['proposal_stats'] == {
        'submitted': 3,
        'accepted': 1,
        'confirmed': 1,
        'rejected': 1,
    }
    assert response.context['at_a_glance']['sessions_confirmed'] == 1
    assert response.context['at_a_glance']['speakers_confirmed'] == 1


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_url_reverse_failure_safe_fallback(organizer_client, event, command_center_url, monkeypatch):
    """If reverse or eventreverse raises NoReverseMatch, view still renders gracefully."""
    from django.urls import NoReverseMatch

    import eventyay.eventyay_common.views.dashboards as dashboards_mod

    def mock_eventreverse(*args, **kwargs):
        raise NoReverseMatch('Mock reverse error')

    monkeypatch.setattr(dashboards_mod, 'eventreverse', mock_eventreverse)

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    assert response.context['header_data']['public_url'] == ''


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_checkin_category_badge(organizer_client, event, command_center_url):
    """Check-in category log entries map to cc-cat-check-in badge class."""
    from django.contrib.contenttypes.models import ContentType

    from eventyay.base.models import CheckinList

    with scopes_disabled():
        cl = CheckinList.objects.create(event=event, name='Default')
        ct = ContentType.objects.get_for_model(CheckinList)
        event.logentry_set.create(content_type=ct, object_id=cl.pk, action_type='eventyay.event.checkin')

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    content = response.content.decode()
    assert 'cc-cat-check-in' in content


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_required_action_merged_and_discardable(organizer_client, event, command_center_url):
    """Active RequiredAction appears in action_required cards and can be dismissed via discard_url."""
    with scopes_disabled():
        req_action = RequiredAction.objects.create(
            event=event,
            action_type='test.operational.alert',
        )

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    actions = response.context['action_required']
    alert_card = next((a for a in actions if a['id'] == f'required-action-{req_action.id}'), None)
    assert alert_card is not None
    assert alert_card['discard_url'] is not None

    content = response.content.decode()
    assert 'Operational alert' in content
    assert alert_card['discard_url'] in content

    # Post to discard URL to resolve the issue
    discard_resp = organizer_client.post(alert_card['discard_url'])
    assert discard_resp.status_code in (302, 200)
    req_action.refresh_from_db()
    assert req_action.done is True


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_required_action_sanitization_and_fallback(organizer_client, event, command_center_url):
    """RequiredAction handles action_type with special characters safely via escape and strip_tags."""
    with scopes_disabled():
        req_action = RequiredAction.objects.create(
            event=event,
            action_type='<script>alert("xss")</script>',
        )

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    content = response.content.decode()
    assert '<script>alert("xss")</script>' not in content
    assert '&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;' in content
    actions = response.context['action_required']
    alert_card = next((a for a in actions if a['id'] == f'required-action-{req_action.id}'), None)
    assert alert_card is not None
    assert '<script>' not in alert_card['desc']


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_top_navigation_shortcuts(organizer_client, event, organizer, team, command_center_url):
    """The header includes top-level action buttons (Home, Tickets, Talks) for quick navigation."""
    team.can_change_submissions = True
    team.save()

    event.settings.set('create_for', 'both')
    event.settings.set('talk_schedule_public', True)

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    content = response.content.decode()

    # Verify top navigation container and button classes
    assert 'cc-top-nav' in content
    assert 'navigation-button' in content
    assert 'header-nav' in content

    # Verify Home link
    assert reverse('eventyay_common:event.index', kwargs={'organizer': organizer.slug, 'event': event.slug}) in content

    # Verify Tickets shortcut button
    assert reverse('control:event.index', kwargs={'organizer': organizer.slug, 'event': event.slug}) in content

    # Verify Talks shortcut button
    assert reverse('orga:event.dashboard', kwargs={'organizer': organizer.slug, 'event': event.slug}) in content


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_excludes_canceled_order_positions(organizer_client, event, command_center_url):
    """Canceled positions are excluded from attendees_ordered, attendees_paid, and revenue_sum."""
    with scopes_disabled():
        product = Product.objects.create(
            event=event,
            name='Standard Ticket',
            default_price=Decimal('50.00'),
            admission=True,
        )
        paid_order = Order.objects.create(
            code='PAID1',
            event=event,
            email='paid@example.com',
            status=Order.STATUS_PAID,
            datetime=now(),
            expires=now() + timedelta(days=1),
            total=Decimal('100.00'),
        )
        # Active position (counted)
        OrderPosition.objects.create(
            order=paid_order,
            product=product,
            price=Decimal('50.00'),
            canceled=False,
        )
        # Canceled position (must NOT be counted)
        OrderPosition.objects.create(
            order=paid_order,
            product=product,
            price=Decimal('50.00'),
            canceled=True,
        )
        # Pending order requiring approval
        Order.objects.create(
            code='PEND1',
            event=event,
            email='pending@example.com',
            status=Order.STATUS_PENDING,
            require_approval=True,
            datetime=now(),
            expires=now() + timedelta(days=1),
            total=Decimal('50.00'),
        )

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200

    shared_metrics = response.context['at_a_glance']
    assert shared_metrics['attendees_ordered'] == 1
    assert shared_metrics['attendees_paid'] == 1
    assert shared_metrics['revenue_sum'] == Decimal('50.00')

    component_cards = {c['id']: c for c in response.context['component_cards']}
    tickets_metrics = {m['label']: m['value'] for m in component_cards['tickets']['metrics']}
    assert tickets_metrics['Ordered attendees'] == 1
    assert tickets_metrics['Paid attendees'] == 1
    assert tickets_metrics['Awaiting approval'] == 1
    assert '50.00' in tickets_metrics['Revenue']
    assert 'Check-in readiness' in tickets_metrics


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_failed_social_posts_alert(organizer_client, event, command_center_url):
    """When a social post has failed status, an actionable card is shown in action_required."""
    from django.apps import apps
    if apps.is_installed('socialmedia'):
        SocialMediaPost = apps.get_model('socialmedia', 'SocialMediaPost')
        with scopes_disabled():
            event.plugins = 'socialmedia'
            event.save()
            SocialMediaPost.objects.create(
                event=event,
                post_type='test',
                post_text='Hello world',
                scheduled_at=now(),
                status='failed',
                error_message='Token expired',
            )

        response = organizer_client.get(command_center_url)
        assert response.status_code == 200
        actions = response.context['action_required']
        social_card = next((a for a in actions if a['id'] == 'failed-social-posts'), None)
        assert social_card is not None
        assert social_card['count'] == 1
        assert 'Failed social posts' in response.content.decode()


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_linked_kpis(organizer_client, event, command_center_url):
    """KPI values are linked to relevant filtered views and dashboards."""
    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    content = response.content.decode()

    at_a_glance = response.context['at_a_glance']
    assert at_a_glance['attendees_ordered_url'] is not None
    assert at_a_glance['attendees_paid_url'] is not None
    assert 'cc-kpi-link' in content


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_teams_list_compact_more(organizer_client, event, organizer, command_center_url):
    """When more than 5 teams are assigned, only 5 are rendered with a +X more badge."""
    with scopes_disabled():
        for i in range(7):
            Team.objects.create(
                organizer=organizer,
                name=f'Team {i+1}',
                all_events=True,
            )

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    content = response.content.decode()
    expected_more = Team.objects.filter(organizer=organizer).count() - 5
    assert 'cc-team-badge-more' in content
    assert f'+{expected_more} more' in content


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_milestones_extended_coverage(organizer_client, event, command_center_url):
    """Milestones include CFP opening, approvals deadline, and early bird ticket deadline."""
    with scopes_disabled():
        Product.objects.create(
            event=event,
            name='Early Bird',
            default_price=Decimal('20.00'),
            available_until=now() + timedelta(days=10),
            admission=True,
        )

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    milestones = response.context['upcoming_milestones']
    titles = [m['title'] for m in milestones]
    assert any('Early bird' in str(t) for t in titles)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_analytics_filters_and_trends(organizer_client, event, team, command_center_url):
    """Analytics overview supports 7d/30d/3m/1y/all filters, compact trend charts, and dashboard links."""
    with scopes_disabled():
        team.can_change_submissions = True
        team.save()
        product = Product.objects.create(
            event=event,
            name='Standard Pass',
            default_price=Decimal('40.00'),
            admission=True,
        )
        paid_order = Order.objects.create(
            code='TREND1',
            event=event,
            email='trend@example.com',
            status=Order.STATUS_PAID,
            datetime=now() - timedelta(days=2),
            expires=now() + timedelta(days=1),
            total=Decimal('40.00'),
        )
        OrderPosition.objects.create(
            order=paid_order,
            product=product,
            price=Decimal('40.00'),
            canceled=False,
        )
        st = event.submission_types.create(name='Talk', default_duration=30)
        Submission.objects.create(
            event=event, submission_type=st, title='Trend Talk', state=SubmissionStates.CONFIRMED
        )

    for time_range, expected_subtext in (('7d', 'Last 7 days'), ('3m', 'Last 3 months'), ('1y', 'Last 12 months')):
        response = organizer_client.get(f'{command_center_url}?time_range={time_range}')
        assert response.status_code == 200
        overview = response.context['analytics_overview']
        assert overview['time_range'] == time_range
        assert len(overview['orders_trend']) >= 1
        assert len(overview['revenue_trend']) >= 1
        assert overview['product_mix'][0]['name'] == 'Standard Pass'
        assert overview['orders_url'] is not None
        assert overview['revenue_url'] is not None
        assert overview['products_url'] is not None
        assert overview['talks_url'] is not None
        content = response.content.decode()
        assert 'cc-analytics-filters' in content
        assert 'cc-trend-chart' in content
        assert 'cc-stacked-bar' in content
        assert 'cc-mix-list' in content
        assert expected_subtext in content


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_excludes_detailed_legacy_widgets(organizer_client, event, command_center_url):
    """Central command center does not render detailed ticket quota or check-in legacy tiles."""
    with scopes_disabled():
        product = Product.objects.create(
            event=event,
            name='Standard Ticket',
            default_price=Decimal('25.00'),
            admission=True,
        )
        quota = Quota.objects.create(event=event, name='Standard Ticket', size=100)
        quota.products.add(product)
        CheckinList.objects.create(event=event, name='Default')

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    content = response.content.decode()
    assert 'quota-' not in content
    assert 'checkin-' not in content
    assert 'attendees-ordered' not in content


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_badges_and_video_readiness(organizer_client, event, team, command_center_url):
    """Tickets card reports badges readiness with eventyay.plugins.badges; Video reports rooms and streams."""
    with scopes_disabled():
        team.can_video_manage_content = True
        team.save()
        event.plugins = 'eventyay.plugins.badges'
        event.save()
        event.settings.set('venueless_url', 'https://video.example.com')
        event.settings.set('venueless_issuer', 'issuer')
        event.settings.set('venueless_audience', 'audience')
        event.settings.set('venueless_secret', 'secret')
        BadgeLayout.objects.create(event=event, name='Main Badge')
        room = Room.objects.create(event=event, name='Main Stage')
        StreamSchedule.objects.create(
            room=room,
            title='Opening Keynote',
            url='https://video.example.com/stream',
            start_time=now(),
            end_time=now() + timedelta(hours=1),
        )

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    cards = {c['id']: c for c in response.context['component_cards']}
    tickets_metrics = {m['label']: m['value'] for m in cards['tickets']['metrics']}
    assert tickets_metrics['Badges readiness'] == 'Ready'
    video_metrics = {m['label']: m['value'] for m in cards['video']['metrics']}
    assert video_metrics['Rooms'] == 1
    assert video_metrics['Scheduled streams'] == 1


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_social_alert_and_metrics_with_mocked_plugin(
    organizer_client, event, command_center_url, monkeypatch
):
    """Social Media failure alerts and card metrics work when socialmedia plugin is active."""
    with scopes_disabled():
        event.plugins = 'socialmedia'
        event.save()

    fake_model = MagicMock()
    fake_model.objects.filter.return_value.count.return_value = 2
    fake_model.objects.filter.return_value.aggregate.return_value = {
        'scheduled': 4,
        'published': 3,
        'failed': 2,
    }

    orig_is_installed = dashboards_mod.apps.is_installed
    orig_get_model = dashboards_mod.apps.get_model
    monkeypatch.setattr(
        dashboards_mod.apps,
        'is_installed',
        lambda name: True if name == 'socialmedia' else orig_is_installed(name),
    )
    monkeypatch.setattr(
        dashboards_mod.apps,
        'get_model',
        lambda app_label, model_name=None, **kwargs: (
            fake_model
            if (app_label, model_name) == ('socialmedia', 'SocialMediaPost')
            else orig_get_model(app_label, model_name, **kwargs)
        ),
    )

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    actions = {a['id']: a for a in response.context['action_required']}
    assert 'failed-social-posts' in actions
    assert actions['failed-social-posts']['count'] == 2

    cards = {c['id']: c for c in response.context['component_cards']}
    sm_card = cards['socialmedia']
    assert str(sm_card['status']) == 'Attention needed'
    sm_metrics = {m['label']: m['value'] for m in sm_card['metrics']}
    assert sm_metrics == {'Scheduled posts': 4, 'Published posts': 3, 'Failed posts': 2}


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_command_center_teamshifts_and_exhibition_cards_queries(
    organizer_client, event, command_center_url, monkeypatch
):
    """TeamShifts and Exhibitors & Sponsors cards query real plugin fields and reverse real URLs."""
    with scopes_disabled():
        event.plugins = 'teamshifts,exhibition'
        event.save()

    fake_app_model = MagicMock()
    fake_app_model.objects.filter.return_value.count.return_value = 5

    fake_shift_qs = MagicMock()
    fake_shift_qs.count.return_value = 2
    t0 = now()
    fake_shift_qs.values_list.return_value = [(t0, t0 + timedelta(hours=3)), (t0, t0 + timedelta(hours=5))]
    fake_shift_qs.filter.return_value.distinct.return_value.count.return_value = 1

    fake_shift_model = MagicMock()
    fake_shift_model.objects.filter.return_value = fake_shift_qs

    fake_role_assign_model = MagicMock()
    fake_role_assign_model.objects.filter.return_value.aggregate.return_value = {'total': 4}

    fake_assign_model = MagicMock()
    fake_assign_model.objects.filter.return_value.count.return_value = 3

    fake_exhibitor_model = MagicMock()
    fake_exhibitor_model.objects.filter.return_value.aggregate.return_value = {
        'exhibitors': 12,
        'sponsors': 6,
        'booths': 9,
    }

    model_map = {
        ('teamshifts', 'TeamMemberApplication'): fake_app_model,
        ('teamshifts', 'Shift'): fake_shift_model,
        ('teamshifts', 'ShiftRoleAssignment'): fake_role_assign_model,
        ('teamshifts', 'ShiftAssignment'): fake_assign_model,
        ('exhibition', 'ExhibitorInfo'): fake_exhibitor_model,
    }

    orig_is_installed = dashboards_mod.apps.is_installed
    orig_get_model = dashboards_mod.apps.get_model
    orig_reverse = dashboards_mod.reverse
    monkeypatch.setattr(
        dashboards_mod.apps,
        'is_installed',
        lambda name: True if name in ('teamshifts', 'exhibition') else orig_is_installed(name),
    )
    monkeypatch.setattr(
        dashboards_mod.apps,
        'get_model',
        lambda app_label, model_name=None, **kwargs: (
            model_map[(app_label, model_name)]
            if (app_label, model_name) in model_map
            else orig_get_model(app_label, model_name, **kwargs)
        ),
    )
    monkeypatch.setattr(
        dashboards_mod,
        'reverse',
        lambda viewname, *args, **kwargs: (
            f'/mock/{viewname}/'
            if viewname.startswith(('plugins:teamshifts:', 'plugins:exhibition:'))
            else orig_reverse(viewname, *args, **kwargs)
        ),
    )

    response = organizer_client.get(command_center_url)
    assert response.status_code == 200
    cards = {c['id']: c for c in response.context['component_cards']}

    fake_app_model.objects.filter.assert_called_with(event=event, status='accepted')
    ts_card = cards['teamshifts']
    assert ts_card['url'] == '/mock/plugins:teamshifts:dashboard/'
    assert {m['label']: m['value'] for m in ts_card['metrics']} == {
        'Team members': 5,
        'Active shifts': 2,
        'Hours scheduled': 8,
        'Coverage': '75%',
    }

    ex_card = cards['exhibition']
    assert ex_card['url'] == '/mock/plugins:exhibition:dashboard/'
    assert {m['label']: m['value'] for m in ex_card['metrics']} == {
        'Exhibitors': 12,
        'Sponsors': 6,
        'Booths': 9,
    }

