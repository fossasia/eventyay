import json
from urllib.parse import unquote

import pytest
from django.test import Client, RequestFactory
from django.urls import reverse

from eventyay.base.models import User
from eventyay.base.models.privacy import (
    ConsentCategory,
    ConsentProvider,
    ConsentRecord,
    ThirdPartyService,
    has_consent,
)
from eventyay.base.settings import GlobalSettingsObject
from eventyay.base.templatetags.privacy_consent import build_consent_config


def _configure_klaro(**overrides):
    gs = GlobalSettingsObject()
    gs.settings.set('privacy_consent_provider', ConsentProvider.KLARO)
    gs.settings.set('privacy_policy_url', 'https://example.org/privacy')
    gs.settings.set('privacy_cookie_policy_url', 'https://example.org/cookies')
    gs.settings.set('privacy_category_analytics_enabled', True)
    gs.settings.set('privacy_category_marketing_enabled', True)
    gs.settings.set('privacy_consent_version', '2')
    gs.settings.set('privacy_policy_version', '1.5')
    for key, value in overrides.items():
        gs.settings.set(key, value)
    return gs


@pytest.fixture
def user(django_user_model):
    return django_user_model.objects.create_user(
        email='privacy-user@example.org',
        password='strong-test-password-123',
        fullname='Privacy User',
    )


@pytest.mark.django_db
def test_anonymous_config_has_no_server_sync():
    _configure_klaro()
    config = build_consent_config(user=None)
    assert 'eventyaySync' not in config


@pytest.mark.django_db
def test_authenticated_config_includes_server_sync(user):
    _configure_klaro()
    ConsentRecord.objects.create(
        user=user,
        categories={'necessary': True, 'analytics': True, 'marketing': False},
        consent_version='2',
        policy_version='1.5',
        locale='en',
        source_page='/events/',
    )
    config = build_consent_config(user=user)
    assert config['eventyaySync']['apiUrl'] == reverse('eventyay_common:account.privacy.api')
    assert config['eventyaySync']['consentVersion'] == '2'
    assert config['eventyaySync']['savedCategories']['analytics'] is True
    assert config['eventyaySync']['savedCategories']['marketing'] is False


@pytest.mark.django_db
def test_api_rejects_anonymous_requests():
    _configure_klaro()
    client = Client()
    url = reverse('eventyay_common:account.privacy.api')
    assert client.get(url).status_code in (302, 401)
    assert client.post(url, data=json.dumps({'categories': {}}), content_type='application/json').status_code in (302, 401)
    assert ConsentRecord.objects.count() == 0


@pytest.mark.django_db
def test_api_post_creates_sanitized_record_and_forces_necessary(user):
    _configure_klaro()
    client = Client()
    client.force_login(user)
    url = reverse('eventyay_common:account.privacy.api')

    response = client.post(
        url,
        data=json.dumps(
            {
                'categories': {
                    'necessary': False,
                    'analytics': True,
                    'marketing': False,
                    'disabled_cat': True,
                },
                'source_page': '/events/demo/?token=secret123#frag',
            }
        ),
        content_type='application/json',
    )
    assert response.status_code == 201
    record = ConsentRecord.objects.get(user=user)
    assert record.categories == {
        'necessary': True,
        'analytics': True,
        'marketing': False,
    }
    assert record.consent_version == '2'
    assert record.policy_version == '1.5'
    assert record.source_page == '/events/demo/'
    assert 'secret123' not in record.source_page

    get_response = client.get(url)
    assert get_response.status_code == 200
    assert get_response.json()['record']['consent_id'] == str(record.consent_id)


@pytest.mark.django_db
def test_account_privacy_page_saves_record_and_updates_cookie(user):
    _configure_klaro()
    ThirdPartyService.objects.create(
        name='ga',
        title='Google Analytics',
        category=ConsentCategory.ANALYTICS,
        enabled=True,
    )
    client = Client()
    client.force_login(user)
    url = reverse('eventyay_common:account.privacy')

    get_resp = client.get(url)
    assert get_resp.status_code == 200
    assert 'Privacy &amp; Cookies' in get_resp.content.decode() or 'Privacy & Cookies' in get_resp.content.decode()
    assert 'Google Analytics' in get_resp.content.decode()

    post_resp = client.post(url, data={'category_analytics': 'on'})
    assert post_resp.status_code == 302
    assert post_resp.url == url

    record = ConsentRecord.latest_for_user(user)
    assert record is not None
    assert record.categories['necessary'] is True
    assert record.categories['analytics'] is True
    assert record.categories['marketing'] is False

    cookie = json.loads(unquote(post_resp.cookies['eventyay_consent'].value))
    assert cookie['ga'] is True


@pytest.mark.django_db
def test_has_consent_helper_for_auth_anonymous_and_disabled(user):
    rf = RequestFactory()
    gs = GlobalSettingsObject()
    gs.settings.set('privacy_consent_provider', ConsentProvider.DISABLED)
    anon_req = rf.get('/')
    assert has_consent(anon_req, 'analytics') is True

    _configure_klaro()
    ThirdPartyService.objects.create(
        name='ga',
        title='Google Analytics',
        category=ConsentCategory.ANALYTICS,
        enabled=True,
    )
    ThirdPartyService.objects.create(
        name='stripe',
        title='Stripe',
        category=ConsentCategory.NECESSARY,
        enabled=True,
    )

    assert has_consent(rf.get('/'), 'stripe') is True
    assert has_consent(rf.get('/'), 'ga') is False

    cookie_req = rf.get('/')
    cookie_req.COOKIES['eventyay_consent'] = json.dumps({'ga': True})
    assert has_consent(cookie_req, 'ga') is True

    ConsentRecord.objects.create(
        user=user,
        categories={'necessary': True, 'analytics': True},
    )
    assert has_consent(user, 'analytics') is True
    assert has_consent(user, 'marketing') is False
