"""
Tests for organizer control panel and event management pages.
These require authentication and organizer team membership.
"""

import re
from urllib.parse import urlparse

import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import Event
from eventyay.base.models.auth import StaffSession
from eventyay.base.models.log import LogEntry
from eventyay.base.settings import GlobalSettingsObject


@pytest.mark.django_db
@pytest.mark.parametrize('route', ['orga:organizer.dashboard', 'orga:event.dashboard'])
def test_dashboard_requires_login(client, event, route):
    kwargs = {'organizer': event.organizer.slug}
    if route == 'orga:event.dashboard':
        kwargs['event'] = event.slug
    response = client.get(reverse(route, kwargs=kwargs))
    assert response.status_code == 302
    assert urlparse(response.url).path in ('/login/', '/orga/login/')


@pytest.mark.django_db
@pytest.mark.parametrize('route', ['orga:event.list', 'orga:organizer.dashboard'])
def test_team_member_sees_event_on_dashboard(organizer_client, event, route):
    kwargs = {'organizer': event.organizer.slug} if route == 'orga:organizer.dashboard' else {}
    response = organizer_client.get(reverse(route, kwargs=kwargs))
    assert response.status_code == 200
    assert event in response.context['current_orga_events']


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver', SITE_NETLOC='testserver', EVENTYAY_OBLIGATORY_2FA=False)
def test_organizer_dashboard_reflects_only_events_available_to_the_team(organizer_client, team, organizer, event):
    with scope(event=event, organizer=organizer):
        draft = Event.objects.create(
            organizer=organizer, name='Draft', slug='draft', live=False, date_from=event.date_from
        )
        team.all_events = False
        team.save(update_fields=['all_events'])
        team.limit_events.add(draft)

    url = reverse('eventyay_common:organizer.dashboard', kwargs={'organizer': organizer.slug})
    restricted = organizer_client.get(url, {'refresh': '1'})
    assert restricted.status_code == 200
    assert restricted.context['is_onboarding'] is True
    assert restricted.context['total_events'] == 1
    assert [row['name'] for row in restricted.context['portfolio_events']] == [str(draft.name)]

    with scope(event=event, organizer=organizer):
        team.limit_events.add(event)
    expanded = organizer_client.get(url, {'refresh': '1'})
    assert expanded.status_code == 200
    assert expanded.context['is_onboarding'] is False
    assert expanded.context['total_events'] == 2
    portfolio = expanded.context['portfolio_events']
    assert [(row['name'], row['is_draft']) for row in portfolio] == [(str(event.name), False), (str(draft.name), True)]
    assert portfolio[0]['dashboard_url'] == reverse(
        'eventyay_common:event.index', kwargs={'organizer': organizer.slug, 'event': event.slug}
    )


@pytest.mark.django_db
@override_settings(
    SITE_URL='https://testserver', SITE_NETLOC='testserver', COMPRESS_ENABLED=False, COMPRESS_OFFLINE=False
)
def test_checkin_list_copy_preserves_popup_fields(organizer_client, event):
    """Keep the source list's selected pop-up fields when saving a copy."""
    selected = ['company', 'attendee_email']
    with scope(organizer=event.organizer, event=event):
        source = event.checkin_lists.create(name='Main entrance', display_popup_fields=selected)

    event_kwargs = {'organizer': event.organizer.slug, 'event': event.slug}
    add_url = reverse('control:event.orders.checkinlists.add', kwargs=event_kwargs)
    copy_url = f'{add_url}?copy_from={source.pk}'
    response = organizer_client.get(copy_url)
    assert response.status_code == 200
    page = BeautifulSoup(response.content, 'html.parser')
    checked = [field['value'] for field in page.select('input[name="display_popup_fields"][checked]')]
    assert checked == selected

    response = organizer_client.post(
        copy_url, {'name': 'Main entrance copy', 'all_products': 'on', 'display_popup_fields': checked}
    )
    assert response.status_code == 302
    with scope(organizer=event.organizer, event=event):
        copied = event.checkin_lists.get(name='Main entrance copy')
        source.refresh_from_db()
        assert copied.display_popup_fields == source.display_popup_fields == selected


@pytest.mark.django_db
def test_admin_dashboard_requires_staff_session(client, staff_user):
    url = reverse('eventyay_admin:admin.dashboard')
    response = client.get(url)
    assert response.status_code == 302
    assert urlparse(response.url).path == '/login/'

    client.force_login(staff_user)
    response = client.get(url)
    assert response.status_code == 302
    assert urlparse(response.url).path == reverse('control:user.sudo')


@pytest.fixture
def admin_client(db, staff_client, staff_user):
    """Staff client with an active sudo/staff session for admin views."""
    session = staff_client.session
    session.save()
    StaffSession.objects.create(
        user=staff_user,
        session_key=session.session_key,
        comment='test',
    )
    return staff_client


@pytest.mark.django_db
class TestEventAdminToken:
    def test_admin_token_rejects_get(self, admin_client, event):
        response = admin_client.get(f'/admin/video/events/{event.pk}/admin')
        assert response.status_code == 405
        event.refresh_from_db()
        assert not (event.config or {}).get('JWT_secrets')

    def test_admin_token_creates_secret_on_post(self, admin_client, event):
        response = admin_client.post(f'/admin/video/events/{event.pk}/admin')
        assert response.status_code == 302
        event.refresh_from_db()
        assert event.config['JWT_secrets']
        assert LogEntry.objects.filter(action_type='event.adminaccess').exists()


@pytest.mark.django_db
class TestGlobalSettingsEmail:
    """Test global settings email functionality."""

    def test_test_email_requires_staff(self, client):
        """Test test email endpoint requires staff permission."""

        url = reverse('eventyay_admin:admin.global.settings.test_email')
        response = client.post(url, {'test_email': 'test@example.com'})
        assert response.status_code == 302

    def test_test_email_rejects_invalid_recipients(self, admin_client):
        url = reverse('eventyay_admin:admin.global.settings.test_email')
        response = admin_client.post(url, {'test_email': 'invalid-email'})
        assert response.status_code == 302
        assert response['Location'].endswith('#tab-email')

    def test_test_email_invalid_sender(self, admin_client):
        gs = GlobalSettingsObject()
        gs.settings.set('mail_from', 'invalid-email')

        url = reverse('eventyay_admin:admin.global.settings.test_email')
        response = admin_client.post(url, {'test_email': 'test@example.com'})
        assert response.status_code == 302
        assert response['Location'].endswith('#tab-email')

    def test_test_email_smtp_unreachable(self, admin_client, monkeypatch, caplog):
        def mock_open(self):
            raise OSError('Network is unreachable')

        monkeypatch.setattr('eventyay.base.email.CustomSMTPBackend.open', mock_open)

        gs = GlobalSettingsObject()
        gs.settings.set('mail_from', 'valid@example.com')
        gs.settings.set('email_vendor', 'smtp')
        gs.settings.set('smtp_host', 'unreachable.example.com')
        gs.settings.set('smtp_port', 25)

        url = reverse('eventyay_admin:admin.global.settings.test_email')
        response = admin_client.post(url, {'test_email': 'test@example.com'})
        assert response.status_code == 302
        assert response['Location'].endswith('#tab-email')

        response = admin_client.post(url, {'test_email': 'test@example.com'}, HTTP_ACCEPT='application/json')
        entry = next(record for record in caplog.records if record.getMessage() == 'Admin SMTP test failed')
        assert entry.exc_info[0] is OSError
        assert response.json() == {
            'status': 'error',
            'message': 'Test email failed to connect or send.',
        }


@pytest.mark.django_db
class TestAdminDashboardConfigLinks:
    @override_settings(EMAIL_HOST='')
    def test_global_settings_links_open_existing_tabs(self, admin_client):
        settings_url = reverse('eventyay_admin:admin.global.settings')
        dashboard = admin_client.get(reverse('eventyay_admin:admin.dashboard'))
        assert dashboard.status_code == 200
        tabs = re.findall(rf'href="{re.escape(settings_url)}#([\w-]+)"', dashboard.content.decode())
        assert tabs == ['tab-email-open', 'tab-email-open']

        settings_page = admin_client.get(settings_url)
        assert settings_page.status_code == 200
        for tab in set(tabs):
            base_tab = tab.removesuffix('-open')
            assert f'<fieldset id="{base_tab}">' in settings_page.content.decode()
