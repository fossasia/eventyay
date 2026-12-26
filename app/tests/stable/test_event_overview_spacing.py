import re
from pathlib import Path

import pytest
from bs4 import BeautifulSoup, NavigableString
from django.contrib.staticfiles import finders
from django.test import override_settings
from django.urls import reverse


def find_internal_comment_panel(soup: BeautifulSoup):
    """Return the panel element whose heading is 'Internal comment'."""
    for panel in soup.select('.panel.panel-default'):
        title = panel.select_one('.panel-title')
        if title and title.get_text(strip=True) == 'Internal comment':
            return panel
    return None


def test_event_overview_widgets_scss_sets_bottom_margin():
    """Scoped Event Overview widget wrapper adds 15px margin (plus 5px border = 20px)."""
    scss_path = finders.find('pretixcontrol/scss/_dashboard.scss')
    assert scss_path is not None
    scss = Path(scss_path).read_text(encoding='utf-8')
    assert re.search(
        r'\.dashboard\.event-overview-widgets\s*\{[^}]*margin-bottom:\s*15px;',
        scss,
    )


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_event_overview_renders_scoped_widgets_and_no_spacer_before_comment(organizer_client, organizer, event):
    """Event Overview scopes its metric widgets wrapper and omits the stray spacer before Internal comment."""
    url = reverse('control:event.index', kwargs={'organizer': organizer.slug, 'event': event.slug})
    response = organizer_client.get(url)
    assert response.status_code == 200

    soup = BeautifulSoup(response.content, 'html.parser')
    widgets_wrapper = soup.select_one('.dashboard.event-overview-widgets')
    assert widgets_wrapper is not None
    assert widgets_wrapper.select('.widget-container')

    comment_panel = find_internal_comment_panel(soup)
    assert comment_panel is not None
    prev = comment_panel.previous_sibling
    while isinstance(prev, NavigableString) and not prev.strip():
        prev = prev.previous_sibling
    assert prev is not None
    assert not (prev.name == 'p' and prev.get_text(strip=True) in {'', '\xa0'})


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_event_overview_omits_empty_widgets_wrapper_without_order_permission(organizer_client, organizer, event, team):
    """When can_view_orders is False and widgets is empty, no empty spacing wrapper is rendered."""
    team.can_view_orders = False
    team.can_change_orders = False
    team.save(update_fields=['can_view_orders', 'can_change_orders'])

    url = reverse('control:event.index', kwargs={'organizer': organizer.slug, 'event': event.slug})
    response = organizer_client.get(url)
    assert response.status_code == 200

    soup = BeautifulSoup(response.content, 'html.parser')
    assert soup.select_one('.dashboard.event-overview-widgets') is None

    comment_panel = find_internal_comment_panel(soup)
    assert comment_panel is not None
    prev = comment_panel.previous_sibling
    while isinstance(prev, NavigableString) and not prev.strip():
        prev = prev.previous_sibling
    assert prev is not None
    assert not (prev.name == 'p' and prev.get_text(strip=True) in {'', '\xa0'})


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_common_event_dashboard_keeps_default_widgets_wrapper(organizer_client, organizer, event):
    """The common event dashboard is not affected by the Event Overview scoping class."""
    url = reverse('eventyay_common:event.index', kwargs={'organizer': organizer.slug, 'event': event.slug})
    response = organizer_client.get(url)
    assert response.status_code == 200

    soup = BeautifulSoup(response.content, 'html.parser')
    assert soup.select_one('.dashboard.event-overview-widgets') is None
