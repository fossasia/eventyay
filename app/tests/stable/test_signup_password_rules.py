import shutil
import subprocess
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from django.contrib.auth.password_validation import (
    MinimumLengthValidator,
    UserAttributeSimilarityValidator,
    get_default_password_validators,
)
from django.urls import reverse

from eventyay.base.models import User


pytestmark = pytest.mark.django_db


class CustomMinimumLengthValidator(MinimumLengthValidator):
    pass


class CustomSimilarityValidator(UserAttributeSimilarityValidator):
    pass


PRODUCTION_PASSWORD_VALIDATORS = (
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
)


def _rule_attrs(item):
    return {
        attr: item.attrs[attr]
        for attr in ('data-password-rule', 'data-min-length', 'data-max-similarity', 'data-user-attributes')
        if attr in item.attrs
    }


def _has_password_rules_script(soup):
    return any(
        script.get('type') == 'module' and 'common/js/password_rules.js' in script.get('src', '')
        for script in soup.find_all('script')
    )


def test_signup_renders_structured_password_rules_for_production_validators(client, settings):
    settings.AUTH_PASSWORD_VALIDATORS = PRODUCTION_PASSWORD_VALIDATORS

    response = client.get(reverse('account_signup'))

    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    rules_list = soup.select_one('ul.password-rules-list')
    assert rules_list is not None

    items = rules_list.find_all('li')
    expected_help_texts = [validator.get_help_text() for validator in get_default_password_validators()]
    assert [item.get_text(strip=True) for item in items] == expected_help_texts
    assert [_rule_attrs(item) for item in items] == [
        {
            'data-password-rule': 'similarity',
            'data-max-similarity': '0.7',
            'data-user-attributes': 'username,first_name,last_name,email',
        },
        {
            'data-password-rule': 'min_length',
            'data-min-length': '8',
        },
        {},
        {
            'data-password-rule': 'numeric',
        },
    ]
    assert _has_password_rules_script(soup)


def test_signup_password_rules_handle_reordered_validators_and_custom_thresholds(client, settings):
    settings.AUTH_PASSWORD_VALIDATORS = (
        {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
        {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
        {
            'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
            'OPTIONS': {'min_length': 10},
        },
        {
            'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
            'OPTIONS': {'max_similarity': 0.8, 'user_attributes': ('email', 'fullname')},
        },
    )

    response = client.get(reverse('account_signup'))

    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    rules_list = soup.select_one('ul.password-rules-list')
    assert rules_list is not None

    items = rules_list.find_all('li')
    expected_help_texts = [validator.get_help_text() for validator in get_default_password_validators()]
    assert [item.get_text(strip=True) for item in items] == expected_help_texts
    assert [_rule_attrs(item) for item in items] == [
        {
            'data-password-rule': 'numeric',
        },
        {},
        {
            'data-password-rule': 'min_length',
            'data-min-length': '10',
        },
        {
            'data-password-rule': 'similarity',
            'data-max-similarity': '0.8',
            'data-user-attributes': 'email,fullname',
        },
    ]
    assert _has_password_rules_script(soup)


def test_signup_degrades_cleanly_when_password_validators_empty(client, settings):
    settings.AUTH_PASSWORD_VALIDATORS = ()

    response = client.get(reverse('account_signup'))

    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    assert soup.select_one('ul.password-rules-list') is None
    assert not _has_password_rules_script(soup)


@pytest.mark.parametrize(
    'password',
    [
        'Abc12!',
        '12345678',
        'password',
        'alice123',
    ],
)
def test_signup_server_side_password_validation_remains_enforced(client, settings, password):
    settings.AUTH_PASSWORD_VALIDATORS = PRODUCTION_PASSWORD_VALIDATORS

    response = client.post(
        reverse('account_signup'),
        {
            'email': 'alice.smith@example.com',
            'password1': password,
            'password2': password,
        },
    )

    assert response.status_code == 200
    assert 'password1' in response.context_data['form'].errors
    assert not User.objects.filter(email='alice.smith@example.com').exists()


def test_signup_accepts_valid_password(client, settings):
    settings.AUTH_PASSWORD_VALIDATORS = PRODUCTION_PASSWORD_VALIDATORS

    response = client.post(
        reverse('account_signup'),
        {
            'email': 'alice.smith@example.com',
            'password1': 'T7!kQ9#vL2@mR4',
            'password2': 'T7!kQ9#vL2@mR4',
        },
    )

    assert response.status_code == 302
    assert User.objects.filter(email='alice.smith@example.com').exists()


def test_signup_custom_validator_subclasses_stay_server_only(client, settings):
    settings.AUTH_PASSWORD_VALIDATORS = (
        {'NAME': f'{__name__}.CustomMinimumLengthValidator'},
        {'NAME': f'{__name__}.CustomSimilarityValidator'},
    )

    response = client.get(reverse('account_signup'))

    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    rules_list = soup.select_one('ul.password-rules-list')
    assert rules_list is not None

    items = rules_list.find_all('li')
    expected_help_texts = [validator.get_help_text() for validator in get_default_password_validators()]
    assert [item.get_text(strip=True) for item in items] == expected_help_texts
    assert [_rule_attrs(item) for item in items] == [{}, {}]


def test_signup_similarity_validator_with_empty_user_attributes_renders_empty_attr(client, settings):
    settings.AUTH_PASSWORD_VALIDATORS = (
        {
            'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
            'OPTIONS': {'user_attributes': ()},
        },
    )

    response = client.get(reverse('account_signup'))

    assert response.status_code == 200
    soup = BeautifulSoup(response.content, 'html.parser')
    rules_list = soup.select_one('ul.password-rules-list')
    assert rules_list is not None

    items = rules_list.find_all('li')
    assert [_rule_attrs(item) for item in items] == [
        {
            'data-password-rule': 'similarity',
            'data-max-similarity': '0.7',
            'data-user-attributes': '',
        }
    ]


def test_password_rules_js_unit_tests():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is not installed')
    test_file = Path(__file__).with_name('test_signup_password_rules.mjs')
    proc = subprocess.run([node, '--test', str(test_file)], check=True, capture_output=True, text=True)
    assert proc.returncode == 0
