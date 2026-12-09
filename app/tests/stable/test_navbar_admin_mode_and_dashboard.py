from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import Team
from eventyay.base.models.auth import StaffSession

APP_DIR = Path(__file__).resolve().parents[2]
APP_BAR_VUE = APP_DIR / 'eventyay' / 'webapp' / 'video' / 'src' / 'components' / 'AppBar.vue'


def _parse_html(response):
    assert response.status_code == 200
    return BeautifulSoup(response.content, 'html.parser')


def _start_staff_session(client, staff_user):
    session = client.session
    if not session.session_key:
        session.save()
    return StaffSession.objects.create(
        user=staff_user,
        session_key=session.session_key,
        comment='',
    )


def _assign_staff_event_access(organizer, staff_user):
    with scope(organizer=organizer):
        team = Team.objects.create(
            organizer=organizer,
            name='Navbar Test Staff Team',
            all_events=True,
            can_change_event_settings=True,
            can_change_submissions=True,
            can_view_orders=True,
            can_change_orders=True,
        )
        team.members.add(staff_user)
    return team


def _assert_inactive_admin_mode_in_dropdown(soup):
    navbar_right = soup.select_one('.navbar-right')
    assert navbar_right is not None
    assert navbar_right.select_one('#button-sudo') is None
    assert 'End admin session' not in navbar_right.get_text()
    for top_item in navbar_right.find_all(recursive=False):
        if top_item.get('id') == 'profile-dropdown' or top_item.select_one('#profile-dropdown') is not None:
            continue
        assert 'Admin mode' not in top_item.get_text()
        assert top_item.find('form', action=lambda href: href and reverse('control:user.sudo') in href) is None

    dropdown = soup.select_one('#profile-dropdown')
    assert dropdown is not None
    dropdown_items = dropdown.select('.dropdown-item')
    labels = [' '.join(item.get_text().split()) for item in dropdown_items]
    assert 'Account' in labels
    assert 'Admin mode' in labels
    assert labels.index('Admin mode') == labels.index('Account') + 1

    sudo_form = dropdown.find('form', action=lambda href: href and reverse('control:user.sudo') in href)
    assert sudo_form is not None
    assert sudo_form.get('method', '').lower() == 'post'
    sudo_button = sudo_form.select_one('button.dropdown-item')
    assert sudo_button is not None
    assert sudo_button.has_attr('data-no-loading')


def _assert_active_admin_session_in_navbar(soup):
    navbar_right = soup.select_one('.navbar-right')
    assert navbar_right is not None
    stop_link = navbar_right.find('a', href=reverse('control:user.sudo.stop'))
    assert stop_link is not None
    assert 'danger' in stop_link.get('class', [])
    assert 'End admin session' in ' '.join(stop_link.get_text().split())

    dropdown = soup.select_one('#profile-dropdown')
    assert dropdown is not None
    assert dropdown.find('form', action=lambda href: href and reverse('control:user.sudo') in href) is None
    assert dropdown.find('a', href=reverse('eventyay_admin:admin.dashboard')) is not None


def _assert_dashboard_link_first_in_navbar(soup):
    dashboard_url = reverse('eventyay_common:dashboard')

    navbar_left = soup.select_one('.navbar-left')
    assert navbar_left is not None
    left_links = [link for link in navbar_left.find_all('a', href=True)]
    assert left_links
    assert left_links[0]['href'] == dashboard_url
    assert 'Dashboard' in ' '.join(left_links[0].get_text().split())
    assert left_links[0].select_one('i.fa-tachometer') is not None

    navbar_header = soup.select_one('.navbar-header')
    assert navbar_header is not None
    mobile_dashboard = navbar_header.find('a', class_='mobile-navbar-view-link', href=dashboard_url)
    assert mobile_dashboard is not None
    assert mobile_dashboard.select_one('i.fa-tachometer') is not None


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize(
    'url_name,needs_event',
    [
        ('eventyay_common:dashboard', False),
        ('control:event.index', True),
        ('orga:event.dashboard', True),
        ('presale:index', False),
    ],
)
def test_staff_inactive_admin_mode_moved_to_profile_dropdown_with_dashboard_link(
    staff_client, staff_user, organizer, event, allow_all_entitlements, url_name, needs_event
):
    _assign_staff_event_access(organizer, staff_user)
    url = (
        reverse(url_name, kwargs={'organizer': organizer.slug, 'event': event.slug})
        if needs_event
        else reverse(url_name)
    )
    soup = _parse_html(staff_client.get(url))

    _assert_dashboard_link_first_in_navbar(soup)
    _assert_inactive_admin_mode_in_dropdown(soup)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize(
    'url_name,needs_event',
    [
        ('eventyay_common:dashboard', False),
        ('control:event.index', True),
        ('orga:event.dashboard', True),
        ('eventyay_admin:admin.dashboard', False),
        ('eventyay_admin:admin.pages', False),
        ('presale:index', False),
    ],
)
def test_staff_active_admin_session_remains_prominent_in_navbar(
    staff_client, staff_user, organizer, event, allow_all_entitlements, url_name, needs_event
):
    if needs_event:
        _assign_staff_event_access(organizer, staff_user)
    _start_staff_session(staff_client, staff_user)
    url = (
        reverse(url_name, kwargs={'organizer': organizer.slug, 'event': event.slug})
        if needs_event
        else reverse(url_name)
    )
    soup = _parse_html(staff_client.get(url))

    _assert_dashboard_link_first_in_navbar(soup)
    _assert_active_admin_session_in_navbar(soup)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize(
    'url_name,needs_event',
    [
        ('eventyay_common:dashboard', False),
        ('control:event.index', True),
        ('presale:index', False),
    ],
)
def test_non_staff_user_sees_dashboard_but_no_admin_mode_controls(
    authenticated_client, user, team, organizer, event, allow_all_entitlements, url_name, needs_event
):
    with scope(organizer=organizer):
        team.members.add(user)
    url = (
        reverse(url_name, kwargs={'organizer': organizer.slug, 'event': event.slug})
        if needs_event
        else reverse(url_name)
    )
    soup = _parse_html(authenticated_client.get(url))

    _assert_dashboard_link_first_in_navbar(soup)
    assert soup.select_one('#button-sudo') is None
    assert soup.find('a', href=reverse('control:user.sudo.stop')) is None
    assert soup.find('form', action=lambda href: href and reverse('control:user.sudo') in href) is None
    dropdown = soup.select_one('#profile-dropdown')
    assert dropdown is not None
    assert 'Admin mode' not in dropdown.get_text()


@pytest.mark.django_db
def test_anonymous_startpage_has_no_dashboard_or_admin_mode_controls(client):
    soup = _parse_html(client.get(reverse('presale:index')))

    dashboard_url = reverse('eventyay_common:dashboard')
    assert soup.select_one('.navbar-left').find('a', href=dashboard_url) is None
    assert soup.select_one('#button-sudo') is None
    assert soup.find('a', href=reverse('control:user.sudo.stop')) is None
    assert soup.find('form', action=lambda href: href and reverse('control:user.sudo') in href) is None


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_event_navbar_places_dashboard_before_view_event_link(
    authenticated_client, user, team, organizer, event, allow_all_entitlements
):
    with scope(organizer=organizer):
        team.members.add(user)
    url = reverse('control:event.index', kwargs={'organizer': organizer.slug, 'event': event.slug})
    soup = _parse_html(authenticated_client.get(url))

    left_links = [link['href'] for link in soup.select('.navbar-left a[href]')]
    dashboard_url = reverse('eventyay_common:dashboard')
    assert left_links[0] == dashboard_url
    assert len(left_links) >= 2
    assert 'View event' in soup.select('.navbar-left a[href]')[1].get_text()


def test_video_app_bar_moves_admin_mode_into_dropdown_and_adds_dashboard_link():
    source = APP_BAR_VUE.read_text(encoding='utf-8')

    brand_pos = source.index('a.navbar-brand')
    dashboard_pos = source.index(':href="dashboardUrl"')
    public_video_pos = source.index('v-if="showPublicVideoLink"')
    assert brand_pos < dashboard_pos < public_video_pos

    assert 'fa-tachometer' in source
    assert "button.admin-mode-btn(v-if=\"showAdminModeStart\"" not in source
    assert '.admin-session-actions(v-if="showAdminModeEnd")' in source
    assert "key: 'adminMode'" in source

    account_idx = source.index("key: 'account'")
    admin_mode_idx = source.index("key: 'adminMode'")
    logout_idx = source.index("key: 'logout'")
    assert account_idx < admin_mode_idx < logout_idx
    assert "item.adminModeInactiveOnly && !showAdminModeStart.value" in source
