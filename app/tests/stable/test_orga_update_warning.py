import pytest
from bs4 import BeautifulSoup
from django.urls import reverse

from eventyay.base.models.auth import StaffSession
from eventyay.base.models.settings import GlobalSettings


@pytest.fixture
def orga_client(organizer_client, team):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    return organizer_client


@pytest.fixture
def update_warning_enabled():
    """Enable the global update warning flag for the test and reset it afterward."""
    gs = GlobalSettings()
    gs.settings.set('update_check_result_warning', True)
    try:
        yield gs
    finally:
        del gs.settings.update_check_result_warning


@pytest.mark.django_db
def test_orga_navbar_renders_update_warning_bell_for_administrator(
    orga_client,
    user,
    event,
    update_warning_enabled,
):
    """Administrators loading /orga/ with an update warning see a working bell link."""
    user.is_administrator = True
    user.is_staff = True
    user.save()

    expected_href = reverse('eventyay_admin:admin.global.update')
    dashboard_url = reverse(
        'orga:event.dashboard',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )

    for url in (dashboard_url, reverse('orga:event.list')):
        response = orga_client.get(url)
        assert response.status_code == 200

        soup = BeautifulSoup(response.content, 'lxml')
        bell_link = soup.select_one('ul.navbar-top-links a.danger:has(i.fa-bell)')
        assert bell_link is not None
        assert bell_link['href'] == expected_href

    expected_settings_url = f'{reverse("eventyay_admin:admin.global.settings")}#tab-update-check'
    follow_response = orga_client.get(expected_href)
    assert follow_response.status_code == 302
    assert follow_response.url == expected_settings_url

    session = orga_client.session
    if not session.session_key:
        session.save()
    StaffSession.objects.create(user=user, session_key=session.session_key, comment='Test update check')

    settings_response = orga_client.get(expected_href, follow=True)
    assert settings_response.status_code == 200
    assert settings_response.redirect_chain[-1][0] == expected_settings_url


@pytest.mark.django_db
@pytest.mark.parametrize('is_administrator,warning_enabled', [(False, True), (True, False)])
def test_orga_navbar_hides_update_warning_bell_when_inapplicable(
    orga_client,
    user,
    event,
    is_administrator,
    warning_enabled,
):
    """The update warning bell is hidden for non-administrators or when no warning is set."""
    user.is_administrator = is_administrator
    user.save()

    gs = GlobalSettings()
    gs.settings.set('update_check_result_warning', warning_enabled)
    try:
        dashboard_url = reverse(
            'orga:event.dashboard',
            kwargs={'organizer': event.organizer.slug, 'event': event.slug},
        )
        response = orga_client.get(dashboard_url)
    finally:
        del gs.settings.update_check_result_warning

    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'lxml')
    assert soup.select_one('ul.navbar-top-links a.danger:has(i.fa-bell)') is None
