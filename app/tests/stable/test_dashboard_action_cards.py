import re
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.template.loader import render_to_string
from django.test import override_settings

from eventyay.base.models import Team

User = get_user_model()


@pytest.fixture
def review_user(db, organizer):
    user = User.objects.create_user(
        email='reviewer@example.com',
        password='reviewpass123',
        fullname='Review User',
        locale='en',
    )
    team = Team.objects.create(
        organizer=organizer,
        name='Review Team',
        all_events=True,
        is_reviewer=True,
    )
    team.members.add(user)
    return user


@pytest.mark.parametrize(
    'permissions,expected_count',
    [
        ((), 0),
        (('can_update_submission',), 1),
        (('can_update_submission', 'can_view_schedule'), 2),
        (('can_update_submission', 'can_view_schedule', 'can_list_speaker'), 3),
        (('can_update_submission', 'can_view_schedule', 'can_list_speaker', 'can_send_mail'), 4),
    ],
)
@pytest.mark.django_db
def test_dashboard_action_cards_and_upcoming_dom_order(event, permissions, expected_count):
    context = {
        'request': type('Req', (), {'event': event})(),
        'can_update_submission': 'can_update_submission' in permissions,
        'can_view_schedule': 'can_view_schedule' in permissions,
        'can_list_speaker': 'can_list_speaker' in permissions,
        'can_send_mail': 'can_send_mail' in permissions,
        'action_required': {
            'unconfirmed_sessions': 1,
            'unscheduled_sessions': 2,
            'incomplete_speakers': 3,
            'pending_notifications': 4,
        },
        'upcoming_items': [],
    }
    html = render_to_string('orga/includes/dashboard_action_cards.html', context)
    soup = BeautifulSoup(html, 'html.parser')

    attention_layout = soup.select_one('.td-attention-layout')
    assert attention_layout is not None

    direct_children = [el for el in attention_layout.find_all(recursive=False)]
    assert len(direct_children) == 2
    assert 'td-action-grid' in direct_children[0].get('class', [])
    assert 'td-upcoming-card' in direct_children[1].get('class', [])

    action_cards = direct_children[0].select(':scope > .td-action-card')
    assert len(action_cards) == expected_count


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver', SITE_NETLOC='testserver')
def test_event_dashboard_renders_action_cards_by_role(organizer_client, team, review_user, event):
    team.can_change_submissions = True
    team.save()

    orga_response = organizer_client.get(event.orga_urls.base, secure=True)
    assert orga_response.status_code == 200
    orga_soup = BeautifulSoup(orga_response.content, 'html.parser')
    assert len(orga_soup.select('.td-attention-layout > .td-action-grid > .td-action-card')) == 4
    assert orga_soup.select_one('.td-attention-layout > .td-action-grid + .td-upcoming-card') is not None

    organizer_client.force_login(review_user)
    review_response = organizer_client.get(event.orga_urls.base, secure=True)
    assert review_response.status_code == 200
    review_soup = BeautifulSoup(review_response.content, 'html.parser')
    assert len(review_soup.select('.td-attention-layout > .td-action-grid > .td-action-card')) == 2
    assert review_soup.select_one('.td-attention-layout > .td-action-grid + .td-upcoming-card') is not None


def test_talks_dashboard_attention_layout_and_responsive_rules():
    css_path = finders.find('eventyay-common/css/common_dashboard.css')
    assert css_path is not None
    css_content = Path(css_path).read_text(encoding='utf-8')

    def extract_rule(selector_pattern, source):
        match = re.search(rf'{selector_pattern}\s*\{{([^}}]+)\}}', source)
        assert match is not None, f'Missing CSS rule for {selector_pattern}'
        return match.group(1)

    def extract_media_block(max_width):
        match = re.search(
            rf'@media\s*\(\s*max-width:\s*{max_width}\s*\)\s*\{{((?:[^{{}}]*\{{[^{{}}]*\}})*\s*)\}}',
            css_content,
        )
        assert match is not None, f'Missing @media (max-width:{max_width}) block'
        return match.group(1)

    # Desktop: .td-attention-layout is a flex container with inline-size containment
    attention_rules = extract_rule(r'\.td-attention-layout', css_content)
    assert re.search(r'display:\s*flex', attention_rules)
    assert re.search(r'align-items:\s*stretch', attention_rules)
    assert re.search(r'container-type:\s*inline-size', attention_rules)

    # Desktop: .td-action-grid shrinks to its rendered cards and has a non-cqi fallback
    action_grid_rules = extract_rule(r'\.td-action-grid', css_content)
    assert re.search(r'flex:\s*0\s+1\s+auto', action_grid_rules)
    assert not re.search(r'flex:\s*1\b', action_grid_rules)
    assert re.search(r'display:\s*grid', action_grid_rules)
    assert re.search(r'grid-auto-flow:\s*column', action_grid_rules)
    assert re.search(r'grid-auto-columns:\s*minmax\(\s*0\s*,\s*1fr\s*\)', action_grid_rules)

    # Modern browsers with container query units use cqi-based 4-column sizing before responsive breakpoints
    supports_match = re.search(
        r'@supports\s*\(\s*width:\s*1cqi\s*\)\s*\{((?:[^{}]*\{[^{}]*\})*\s*)\}',
        css_content,
    )
    assert supports_match is not None, 'Missing @supports (width: 1cqi) block'
    supports_action_grid_rules = extract_rule(r'\.td-action-grid', supports_match.group(1))
    assert re.search(
        r'grid-auto-columns:\s*minmax\(\s*0\s*,\s*calc\(\s*\(\s*100cqi\s*-\s*220px\s*-\s*4\s*\*\s*var\(--td-card-gap,\s*12px\)\s*\)\s*/\s*4\s*\)\s*\)',
        supports_action_grid_rules,
    )
    assert supports_match.start() < css_content.index('@media (max-width:1200px)')

    # Empty action grid is hidden and .td-upcoming-card expands to full desktop width
    empty_grid_rules = extract_rule(r'\.td-action-grid:not\(:has\(>\s*\.td-action-card\)\)', css_content)
    assert re.search(r'display:\s*none', empty_grid_rules)

    upcoming_rules = extract_rule(r'\.td-upcoming-card', css_content)
    assert re.search(r'flex:\s*0\s+1\s+220px', upcoming_rules)
    assert re.search(r'min-width:\s*200px', upcoming_rules)
    assert re.search(r'box-sizing:\s*border-box', upcoming_rules)

    upcoming_expanded_rules = extract_rule(
        r'\.td-attention-layout:not\(:has\(\.td-action-card\)\)\s+\.td-upcoming-card',
        css_content,
    )
    assert re.search(r'flex:\s*1\s+1\s+auto', upcoming_expanded_rules)
    assert re.search(r'min-width:\s*0', upcoming_expanded_rules)

    # Breakpoint 1200px: 2-column action grid and full-width stacked Upcoming card
    tablet_block = extract_media_block('1200px')
    tablet_grid_rules = extract_rule(r'\.td-action-grid', tablet_block)
    assert re.search(r'flex:\s*none', tablet_grid_rules)
    assert re.search(r'grid-auto-flow:\s*row', tablet_grid_rules)
    assert re.search(r'grid-auto-columns:\s*unset', tablet_grid_rules)
    assert re.search(r'grid-template-columns:\s*repeat\(\s*2\s*,\s*minmax\(\s*0\s*,\s*1fr\s*\)\s*\)', tablet_grid_rules)

    tablet_attention_rules = extract_rule(r'\.td-attention-layout', tablet_block)
    assert re.search(r'display:\s*grid', tablet_attention_rules)
    assert re.search(r'grid-template-columns:\s*1fr', tablet_attention_rules)

    tablet_upcoming_rules = extract_rule(r'\.td-upcoming-card', tablet_block)
    assert re.search(r'flex:\s*none', tablet_upcoming_rules)
    assert re.search(r'min-width:\s*0', tablet_upcoming_rules)

    # Mobile 767px: 1-column stacked action grid
    mobile_block = extract_media_block('767px')
    mobile_grid_match = re.search(r'\.td-action-grid[^{]*\{([^}]+)\}', mobile_block)
    assert mobile_grid_match is not None
    assert re.search(r'grid-template-columns:\s*1fr', mobile_grid_match.group(1))
