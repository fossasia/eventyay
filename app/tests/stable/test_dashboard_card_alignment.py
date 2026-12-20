import re
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from django.contrib.staticfiles import finders
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django_scopes import scopes_disabled

from eventyay.base.models import Event


def load_dashboard_css() -> str:
    """Return the contents of common_dashboard.css."""
    css_path = finders.find('eventyay-common/css/common_dashboard.css')
    assert css_path is not None
    return Path(css_path).read_text(encoding='utf-8')


def declarations_for(css: str, *selectors: str) -> str:
    """Return joined declarations for every top-level rule naming all given selectors."""
    stripped = re.sub(r'/\*.*?\*/', '', css, flags=re.DOTALL)
    wanted = {selector.strip() for selector in selectors}
    blocks = []
    for rule in re.finditer(r'([^{}]*)\{([^{}]*)\}', stripped):
        names = {name.strip() for name in rule.group(1).split(',') if name.strip()}
        if wanted.issubset(names):
            blocks.append(rule.group(2))
    return '\n'.join(blocks)


def extract_subgrid_block(css: str) -> tuple[int, str]:
    """Return the start offset and inner CSS of the @supports subgrid block."""
    marker = '@supports (grid-template-rows: subgrid)'
    start = css.find(marker)
    assert start != -1, f'{marker} block is missing from common_dashboard.css'
    brace_open = css.find('{', start)
    assert brace_open != -1

    depth = 0
    for idx in range(brace_open, len(css)):
        if css[idx] == '{':
            depth += 1
        elif css[idx] == '}':
            depth -= 1
            if depth == 0:
                return start, css[brace_open + 1 : idx]
    raise AssertionError('Unclosed @supports (grid-template-rows: subgrid) block')


def visible_direct_children(card) -> list:
    """Return direct child tags that occupy grid rows inside a subgrid card."""
    return [
        child
        for child in card.find_all(recursive=False)
        if child.name != 'script' and 'od-is-hidden' not in (child.get('class') or [])
    ]


def assert_card_slots(cards: list, slot_groups: tuple[set[str], ...]) -> None:
    """Assert every rendered card has four visible children matching the expected slot classes."""
    assert cards
    for card in cards:
        children = visible_direct_children(card)
        assert len(children) == len(slot_groups)
        for child, expected_classes in zip(children, slot_groups):
            child_tokens = set(child.get('class') or []) | {child.name}
            assert child_tokens & expected_classes


def test_dashboard_card_shared_header_wrapping_and_padding_rules():
    """Shared card rules stack icons above wrapping headings with consistent padding and tones."""
    css = load_dashboard_css()

    header_rules = declarations_for(css, '.td-kpi-top', '.td-action-header', '.od-kpi-top', '.od-action-header')
    assert re.search(r'display:\s*flex', header_rules)
    assert re.search(r'flex-direction:\s*column', header_rules)
    assert re.search(r'align-items:\s*flex-start', header_rules)
    assert re.search(r'min-width:\s*0', header_rules)
    assert 'align-items: center' not in header_rules
    assert 'flex-direction: row' not in header_rules

    label_rules = declarations_for(
        css,
        '.td-kpi-label',
        '.td-action-title',
        '.od-kpi-label',
        '.od-action-title',
        '.od-start-card h3',
    )
    assert re.search(r'max-width:\s*100%', label_rules)
    assert re.search(r'overflow-wrap:\s*anywhere', label_rules)
    assert re.search(r'-webkit-hyphens:\s*auto', label_rules)
    assert re.search(r'(?:^|[;\s])hyphens:\s*auto', label_rules)

    icon_outline_rules = declarations_for(
        css,
        '.td-kpi-icon',
        '.td-action-icon',
        '.od-kpi-icon',
        '.od-action-icon',
        '.od-start-icon',
        '.od-tool-head .fa',
    )
    assert 'box-shadow:' in icon_outline_rules
    assert 'inset 0 0 0 1px' in icon_outline_rules

    td_tokens = declarations_for(css, '.td-dashboard')
    assert re.search(r'--td-card-padding:\s*16px', td_tokens)

    upcoming_card_rules = declarations_for(css, '.td-upcoming-card')
    assert re.search(r'padding:\s*var\(--td-card-padding\)', upcoming_card_rules)
    assert re.search(r'box-sizing:\s*border-box', upcoming_card_rules)

    action_card_rules = declarations_for(css, '.td-action-card')
    assert re.search(r'padding:\s*var\(--td-card-padding\)', action_card_rules)
    assert re.search(r'box-sizing:\s*border-box', action_card_rules)

    kpi_card_rules = declarations_for(css, '.td-kpi-card', '.td-status-card')
    assert re.search(r'padding:\s*var\(--td-card-padding\)', kpi_card_rules)
    assert re.search(r'box-sizing:\s*border-box', kpi_card_rules)

    od_action_card_rules = declarations_for(css, '.od-action-card')
    assert re.search(r'padding:\s*16px', od_action_card_rules)
    assert re.search(r'box-sizing:\s*border-box', od_action_card_rules)

    od_kpi_card_rules = declarations_for(css, '.od-kpi-card')
    assert re.search(r'padding:\s*16px', od_kpi_card_rules)
    assert re.search(r'box-sizing:\s*border-box', od_kpi_card_rules)

    od_start_card_rules = declarations_for(css, '.od-start-card')
    assert re.search(r'padding:\s*16px', od_start_card_rules)
    assert re.search(r'box-sizing:\s*border-box', od_start_card_rules)

    kpi_value_rules = declarations_for(css, '.td-kpi-value')
    status_value_rules = declarations_for(css, '.td-status-card-value')
    assert re.search(r'margin-top:\s*6px', kpi_value_rules)
    assert re.search(r'margin-top:\s*6px', status_value_rules)
    assert re.search(r'line-height:\s*1\b', status_value_rules)
    assert re.search(r'min-width:\s*0', kpi_value_rules)
    assert re.search(r'overflow-wrap:\s*break-word', kpi_value_rules)
    assert re.search(r'min-width:\s*0', status_value_rules)
    assert re.search(r'overflow-wrap:\s*break-word', status_value_rules)

    orange_card_rules = declarations_for(css, '.td-kpi-card.td-kpi-orange')
    assert 'var(--td-orange)' in orange_card_rules
    assert 'var(--td-orange-soft)' in orange_card_rules

    orange_icon_rules = declarations_for(css, '.td-kpi-orange .td-kpi-icon')
    assert 'var(--td-orange)' in orange_icon_rules
    assert 'var(--td-orange-soft)' in orange_icon_rules

    live_icon_rules = declarations_for(css, '.td-status-card-live .td-kpi-icon')
    assert 'var(--td-green)' in live_icon_rules
    assert 'var(--td-green-soft)' in live_icon_rules

    off_icon_rules = declarations_for(css, '.td-status-card-off .td-kpi-icon')
    assert 'var(--td-red)' in off_icon_rules
    assert 'var(--td-red-soft)' in off_icon_rules


def test_dashboard_card_subgrid_row_alignment_rules():
    """Subgrid rules sit after base grid rules and align the four card parts across each row."""
    css = load_dashboard_css()
    base_od_grid = re.search(r'(?:^|\n)\.od-kpi-grid\s*\{[^}]*grid-template-columns:', css)
    assert base_od_grid is not None

    subgrid_pos, subgrid_css = extract_subgrid_block(css)
    assert subgrid_pos > base_od_grid.start(), (
        '@supports subgrid block must appear after base .od-kpi-grid column rules'
    )

    grid_rules = declarations_for(
        subgrid_css,
        '.td-kpi-grid',
        '.td-action-grid',
        '.od-kpi-grid',
        '.od-action-grid',
        '.od-card-grid--4:has(> .od-start-card)',
    )
    assert re.search(r'grid-auto-rows:\s*auto auto auto 1fr', grid_rules)

    card_rules = declarations_for(
        subgrid_css,
        '.td-kpi-grid > .td-kpi-card',
        '.td-action-grid > .td-action-card',
        '.od-kpi-grid > .od-kpi-card',
        '.od-action-grid > .od-action-card',
        '.od-card-grid--4 > .od-start-card',
    )
    assert re.search(r'display:\s*grid', card_rules)
    assert re.search(r'grid-row:\s*span 4', card_rules)
    assert re.search(r'grid-template-rows:\s*subgrid', card_rules)
    assert re.search(r'row-gap:\s*8px', card_rules)
    assert re.search(r'height:\s*auto', card_rules)

    link_rules = declarations_for(
        subgrid_css,
        '.td-kpi-grid .td-kpi-link',
        '.td-action-grid .td-action-btn',
        '.td-action-grid .td-action-ok',
        '.od-kpi-grid .od-kpi-link',
        '.od-action-grid .od-action-btn',
        '.od-action-grid .od-action-hint',
        '.od-card-grid--4 > .od-start-card > .od-card-link',
    )
    assert re.search(r'align-self:\s*end', link_rules)

    action_footer_rules = declarations_for(
        subgrid_css,
        '.td-action-grid .td-action-btn',
        '.td-action-grid .td-action-ok',
        '.od-action-grid .od-action-btn',
        '.od-action-grid .od-action-hint',
    )
    assert re.search(r'justify-self:\s*start', action_footer_rules)


@pytest.mark.django_db
@override_settings(
    SITE_URL='https://testserver',
    EVENTYAY_OBLIGATORY_2FA=False,
    COMPRESS_ENABLED=False,
    COMPRESS_OFFLINE=False,
)
def test_talks_dashboard_cards_have_four_part_structure_for_subgrid(organizer_client, organizer, event, team):
    """Every Talks dashboard KPI and action card renders the four child tracks expected by subgrid."""
    with scopes_disabled():
        team.can_change_submissions = True
        team.is_reviewer = True
        team.save()

    url = reverse('orga:event.dashboard', kwargs={'organizer': organizer.slug, 'event': event.slug})
    response = organizer_client.get(url)
    assert response.status_code == 200

    html = response.content.decode()
    assert 'common_dashboard.css' in html
    soup = BeautifulSoup(html, 'html.parser')

    assert_card_slots(
        soup.select('.td-kpi-grid > .td-kpi-card'),
        (
            {'td-kpi-top'},
            {'td-kpi-value', 'td-status-card-value'},
            {'td-kpi-hint'},
            {'td-kpi-link'},
        ),
    )
    assert_card_slots(
        soup.select('.td-action-grid > .td-action-card'),
        (
            {'td-action-header'},
            {'td-action-count'},
            {'td-action-desc'},
            {'td-action-btn', 'td-action-ok'},
        ),
    )


@pytest.mark.django_db
@override_settings(
    SITE_URL='https://testserver',
    EVENTYAY_OBLIGATORY_2FA=False,
    COMPRESS_ENABLED=False,
    COMPRESS_OFFLINE=False,
)
def test_organizer_dashboard_cards_have_four_part_structure_for_subgrid(organizer_client, organizer, event):
    """Every Organizer dashboard action and KPI card renders four visible child tracks for subgrid."""
    with scopes_disabled():
        event.live = True
        event.date_from = timezone.now()
        event.save()
        Event.objects.create(
            organizer=organizer,
            name='Draft Event',
            slug='draft-event',
            live=False,
            date_from=timezone.now(),
        )

    url = reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug})
    response = organizer_client.get(url + '?refresh=1')
    assert response.status_code == 200

    html = response.content.decode()
    assert 'common_dashboard.css' in html
    soup = BeautifulSoup(html, 'html.parser')

    assert_card_slots(
        soup.select('.od-action-grid > .od-action-card'),
        (
            {'od-action-header'},
            {'od-action-count'},
            {'od-action-desc'},
            {'od-action-btn', 'od-action-hint'},
        ),
    )
    assert_card_slots(
        soup.select('.od-kpi-grid > .od-kpi-card'),
        (
            {'od-kpi-top'},
            {'od-kpi-value'},
            {'od-kpi-hint', 'od-kpi-filter'},
            {'od-kpi-link'},
        ),
    )


@pytest.mark.django_db
@override_settings(
    SITE_URL='https://testserver',
    EVENTYAY_OBLIGATORY_2FA=False,
    COMPRESS_ENABLED=False,
    COMPRESS_OFFLINE=False,
)
def test_organizer_onboarding_cards_have_four_part_structure_for_subgrid(organizer_client, organizer):
    """Every Organizer getting-started card renders four visible child tracks for subgrid alignment."""
    url = reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug})
    response = organizer_client.get(url)
    assert response.status_code == 200

    html = response.content.decode()
    assert 'common_dashboard.css' in html
    soup = BeautifulSoup(html, 'html.parser')

    assert_card_slots(
        soup.select('.od-card-grid--4 > .od-start-card'),
        (
            {'od-start-icon'},
            {'h3'},
            {'p'},
            {'od-card-link'},
        ),
    )
