import base64
import json
import time
from unittest.mock import patch
from urllib.parse import urlparse

import pytest
from django.urls import reverse
from django_otp.oath import TOTP
from django_otp.plugins.otp_totp.models import TOTPDevice
from webauthn.authentication.verify_authentication_response import VerifiedAuthentication
from webauthn.helpers.structs import CredentialDeviceType

from eventyay.base.models import WebAuthnDevice
from eventyay.helpers.u2f import websafe_encode


pytestmark = pytest.mark.django_db

MALFORMED_WEBAUTHN_INPUTS = [
    '{',
    ' {',
    '{not json}',
    '{"id": ',
    '{"id": ' + '1' * 5000 + '}',
    pytest.param('{"id":' * 100000, id='deeply nested'),
    '{"id": "\\u0000"}',
    '{"id": "\\ud800"}',
    '{"id": "prefix\\udfff"}',
]


def _start_2fa_login_session(client, user):
    user.require_2fa = True
    user.save(update_fields=['require_2fa'])
    TOTPDevice.objects.create(user=user, name='Authenticator', confirmed=True)
    session = client.session
    session['eventyay_auth_2fa_user'] = user.pk
    session['eventyay_auth_2fa_time'] = str(int(time.time()))
    session.save()
    url = reverse('auth.login.2fa')
    assert client.get(url).status_code == 200
    assert 'webauthn_challenge' in client.session
    return url


@pytest.mark.parametrize('raw_token', MALFORMED_WEBAUTHN_INPUTS)
def test_login_2fa_rejects_malformed_json_token_without_500(client, user, raw_token):
    url = _start_2fa_login_session(client, user)

    response = client.post(url, {'token': raw_token})

    assert response.status_code == 302
    assert response.url == url
    assert '_auth_user_id' not in client.session
    assert client.session['eventyay_auth_2fa_user'] == user.pk

    page = client.get(response.url)
    assert page.status_code == 200
    assert 'Invalid code, please try again.' in page.content.decode()


def test_login_2fa_preserves_safe_next_on_malformed_json(client, user):
    url = _start_2fa_login_session(client, user)

    response = client.post(f'{url}?next=/common/organizers/', {'token': '{'})

    assert response.status_code == 302
    assert response.url == f'{url}?next=/common/organizers/'


@pytest.mark.parametrize('raw_token', ['{}', '{"id": ""}', '{"id": 123}', '{"id": ["bad"]}'])
def test_login_2fa_rejects_non_string_credential_id_without_500(client, user, raw_token):
    WebAuthnDevice.objects.create(user=user, name='Key 1', confirmed=False)
    WebAuthnDevice.objects.create(user=user, name='Key 2', confirmed=False)
    url = _start_2fa_login_session(client, user)

    response = client.post(url, {'token': raw_token})

    assert response.status_code == 302
    assert response.url == url
    page = client.get(response.url)
    assert 'Invalid code, please try again.' in page.content.decode()


@pytest.mark.parametrize('raw_webauthn', ['{}', '{"id": ""}', '{"id": 123}', '{"id": ["bad"]}'])
def test_reauth_rejects_non_string_credential_id_without_500(authenticated_client, user, raw_webauthn):
    WebAuthnDevice.objects.create(user=user, name='Key 1', confirmed=False)
    WebAuthnDevice.objects.create(user=user, name='Key 2', confirmed=False)
    url = reverse('control:user.reauth')
    assert authenticated_client.get(url).status_code == 200

    response = authenticated_client.post(url, {'webauthn': raw_webauthn, 'password': 'testpass123'})

    assert response.status_code == 200
    assert 'This combination of credentials is not known to our system.' in response.content.decode()
    assert 'eventyay_auth_login_time' not in authenticated_client.session


def test_login_2fa_allows_valid_totp_after_malformed_json_attempt(client, user):
    url = _start_2fa_login_session(client, user)
    assert client.post(url, {'token': '{'}).status_code == 302

    device = TOTPDevice.objects.get(user=user)
    totp = TOTP(device.bin_key, device.step, device.t0, device.digits, device.drift)
    totp.time = time.time()

    response = client.post(url, {'token': str(totp.token()).zfill(6)})

    assert response.status_code == 302
    assert response.url == reverse('eventyay_common:dashboard')
    assert int(client.session['_auth_user_id']) == user.pk


def test_login_2fa_valid_webauthn_assertion_still_succeeds(client, user, settings):
    device = WebAuthnDevice.objects.create(
        user=user,
        name='Security key',
        confirmed=True,
        credential_id='cred-123',
        pub_key=websafe_encode(b'public-key'),
        sign_count=1,
    )
    url = _start_2fa_login_session(client, user)
    challenge = base64.b64decode(client.session['webauthn_challenge'])
    payload = {'id': 'cred-123'}

    with patch(
        'webauthn.verify_authentication_response',
        return_value=VerifiedAuthentication(b'cred-123', 2, CredentialDeviceType.SINGLE_DEVICE, True, True),
    ) as mock_verify:
        response = client.post(url, {'token': json.dumps(payload)})

    mock_verify.assert_called_once_with(
        credential=payload,
        expected_challenge=challenge,
        expected_rp_id=urlparse(settings.SITE_URL).hostname,
        expected_origin=settings.SITE_URL,
        credential_public_key=b'public-key',
        credential_current_sign_count=1,
    )
    assert response.status_code == 302
    assert response.url == reverse('eventyay_common:dashboard')
    assert int(client.session['_auth_user_id']) == user.pk
    assert 'webauthn_challenge' not in client.session
    device.refresh_from_db()
    assert device.sign_count == 2


@pytest.mark.parametrize('raw_webauthn', MALFORMED_WEBAUTHN_INPUTS)
def test_reauth_rejects_malformed_webauthn_without_500(authenticated_client, raw_webauthn):
    url = reverse('control:user.reauth')
    assert authenticated_client.get(url).status_code == 200
    assert 'webauthn_challenge' in authenticated_client.session

    response = authenticated_client.post(url, {'webauthn': raw_webauthn})

    assert response.status_code == 200
    assert 'This field is required.' in response.content.decode()
    assert 'eventyay_auth_login_time' not in authenticated_client.session


@pytest.mark.parametrize('raw_webauthn', [*MALFORMED_WEBAUTHN_INPUTS, '{"id": "unknown"}'])
def test_reauth_rejects_malformed_webauthn_even_with_valid_password(authenticated_client, raw_webauthn):
    url = reverse('control:user.reauth')
    assert authenticated_client.get(url).status_code == 200

    response = authenticated_client.post(url, {'webauthn': raw_webauthn, 'password': 'testpass123'})

    assert response.status_code == 200
    assert 'This combination of credentials is not known to our system.' in response.content.decode()
    assert 'eventyay_auth_login_time' not in authenticated_client.session


def test_reauth_valid_webauthn_assertion_still_succeeds(authenticated_client, user, settings):
    device = WebAuthnDevice.objects.create(
        user=user,
        name='Security key',
        confirmed=True,
        credential_id='cred-456',
        pub_key=websafe_encode(b'public-key'),
        sign_count=4,
    )
    url = reverse('control:user.reauth')
    assert authenticated_client.get(url).status_code == 200
    challenge = base64.b64decode(authenticated_client.session['webauthn_challenge'])
    payload = {'id': 'cred-456'}

    with patch(
        'webauthn.verify_authentication_response',
        return_value=VerifiedAuthentication(b'cred-456', 5, CredentialDeviceType.SINGLE_DEVICE, True, True),
    ) as mock_verify:
        response = authenticated_client.post(url, {'webauthn': json.dumps(payload)})

    mock_verify.assert_called_once_with(
        credential=payload,
        expected_challenge=challenge,
        expected_rp_id=urlparse(settings.SITE_URL).hostname,
        expected_origin=settings.SITE_URL,
        credential_public_key=b'public-key',
        credential_current_sign_count=4,
    )
    assert response.status_code == 302
    assert response.url == reverse('control:index')
    assert 'eventyay_auth_login_time' in authenticated_client.session
    assert 'webauthn_challenge' not in authenticated_client.session
    device.refresh_from_db()
    assert device.sign_count == 5
