import pytest
from django.test import Client
from django.urls import reverse
from django.utils.timezone import now

from eventyay.base.models.log import LogEntry
from eventyay.base.models.page import LegalPageRole, Page, resolve_legal_page_status
from eventyay.base.models.privacy import (
    ConsentCategory,
    ConsentProvider,
    ConsentRecord,
    DPAStatus,
    ThirdPartyService,
)
from eventyay.base.settings import GlobalSettingsObject
from eventyay.control.forms.privacy_admin import PrivacyExternalCMPForm, ThirdPartyServiceForm


@pytest.fixture
def admin_user(django_user_model):
    return django_user_model.objects.create_superuser(
        email='privacy-admin@example.org',
        password='admin-strong-password-123',
    )


@pytest.fixture
def regular_user(django_user_model):
    return django_user_model.objects.create_user(
        email='regular-user@example.org',
        password='user-strong-password-123',
        fullname='Regular User',
    )


def _enable_admin_session(client, user):
    client.force_login(user)
    user.staffsession_set.create(date_start=now(), session_key=client.session.session_key)


@pytest.mark.django_db
def test_all_seven_privacy_tabs_render_for_admin(admin_user):
    client = Client()
    _enable_admin_session(client, admin_user)
    for url_name in (
        'eventyay_admin:admin.global.privacy',
        'eventyay_admin:admin.global.privacy.legal',
        'eventyay_admin:admin.global.privacy.consent',
        'eventyay_admin:admin.global.privacy.services',
        'eventyay_admin:admin.global.privacy.external',
        'eventyay_admin:admin.global.privacy.records',
        'eventyay_admin:admin.global.privacy.audit',
    ):
        response = client.get(reverse(url_name))
        assert response.status_code == 200, url_name


@pytest.mark.django_db
def test_privacy_tabs_require_admin_permission(regular_user):
    client = Client()
    client.force_login(regular_user)
    response = client.get(reverse('eventyay_admin:admin.global.privacy'))
    assert response.status_code in (302, 403)


@pytest.mark.django_db
def test_service_crud_preset_and_audit_log(admin_user):
    client = Client()
    _enable_admin_session(client, admin_user)

    # Create
    create_resp = client.post(
        reverse('eventyay_admin:admin.global.privacy.services.add'),
        data={
            'name': 'matomo',
            'title': 'Matomo',
            'provider': 'InnoCraft',
            'purpose': 'Self-hosted analytics',
            'category': ConsentCategory.ANALYTICS.value,
            'enabled': 'on',
            'script_source': 'https://analytics.example.org/matomo.js',
            'privacy_policy_url': 'https://example.org/privacy',
            'cookie_names': '_pk_id\n^_pk_ses\\.',
            'data_processed': 'Page views',
            'country_region': 'EU',
            'dpa_status': DPAStatus.SIGNED.value,
        },
    )
    assert create_resp.status_code == 302
    service = ThirdPartyService.objects.get(name='matomo')
    assert service.dpa_status == DPAStatus.SIGNED.value
    assert LogEntry.objects.filter(action_type='eventyay.privacy.service.created').exists()

    # Toggle off
    toggle_resp = client.post(
        reverse('eventyay_admin:admin.global.privacy.services.toggle', kwargs={'pk': service.pk})
    )
    assert toggle_resp.status_code == 302
    service.refresh_from_db()
    assert service.enabled is False
    assert LogEntry.objects.filter(action_type='eventyay.privacy.service.toggled').exists()

    # Preset quick-add (starts disabled)
    preset_resp = client.post(
        reverse('eventyay_admin:admin.global.privacy.services.preset'),
        data={'preset': 'google-analytics'},
    )
    assert preset_resp.status_code == 302
    preset_service = ThirdPartyService.objects.get(name='google-analytics')
    assert preset_service.enabled is False

    # Delete
    delete_resp = client.post(
        reverse('eventyay_admin:admin.global.privacy.services.delete', kwargs={'pk': service.pk})
    )
    assert delete_resp.status_code == 302
    assert not ThirdPartyService.objects.filter(pk=service.pk).exists()
    assert LogEntry.objects.filter(action_type='eventyay.privacy.service.deleted').exists()


@pytest.mark.django_db
def test_service_form_rejects_invalid_cookie_regex():
    form = ThirdPartyServiceForm(
        data={
            'name': 'bad-regex',
            'title': 'Bad Regex',
            'category': ConsentCategory.ANALYTICS.value,
            'cookie_names': '^_ga_[unclosed',
            'dpa_status': DPAStatus.UNKNOWN.value,
        }
    )
    assert not form.is_valid()
    assert 'cookie_names' in form.errors


@pytest.mark.django_db
def test_legal_page_resolution_precedence():
    gs = GlobalSettingsObject()
    gs.settings.set('privacy_policy_url', 'https://example.org/fallback-privacy')
    status = resolve_legal_page_status(LegalPageRole.PRIVACY_POLICY.value, gs.settings)
    assert status['source'] == 'external_url'
    assert status['url'] == 'https://example.org/fallback-privacy'

    gs.settings.set('footer_page_privacy_text', '<p>Built-in privacy policy</p>')
    status = resolve_legal_page_status(LegalPageRole.PRIVACY_POLICY.value, gs.settings)
    assert status['source'] == 'default_page'

    page = Page.objects.create(
        title='Custom Privacy',
        slug='custom-privacy',
        text='Policy text',
        legal_role=LegalPageRole.PRIVACY_POLICY.value,
        version='3.0',
        is_published=True,
    )
    status = resolve_legal_page_status(LegalPageRole.PRIVACY_POLICY.value, gs.settings)
    assert status['source'] == 'page'
    assert status['page'] == page
    assert status['version'] == '3.0'


@pytest.mark.django_db
def test_external_cmp_has_no_inline_script_and_disables_klaro():
    form = PrivacyExternalCMPForm(
        data={
            'privacy_cmp_provider_name': 'OneTrust',
            'privacy_cmp_script_url': 'https://cdn.cookielaw.org/scripttemplates/otSDKStub.js',
            'activate_external_cmp': True,
        }
    )
    assert 'privacy_cmp_inline_script' not in form.fields
    assert form.is_valid()
    form.save()

    gs = GlobalSettingsObject()
    assert gs.settings.get('privacy_consent_provider') == ConsentProvider.EXTERNAL


@pytest.mark.django_db
def test_consent_records_tab_filters_by_email(admin_user, regular_user):
    ConsentRecord.objects.create(
        user=regular_user,
        categories={'necessary': True, 'analytics': True},
        consent_version='1',
        locale='en',
        source_page='/events/',
    )
    client = Client()
    _enable_admin_session(client, admin_user)
    response = client.get(
        reverse('eventyay_admin:admin.global.privacy.records'),
        {'q': 'regular-user@example.org'},
    )
    assert response.status_code == 200
    assert 'regular-user@example.org' in response.content.decode()
