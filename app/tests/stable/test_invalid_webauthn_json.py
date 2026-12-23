import base64
import time

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse


INVALID_JSON_PAYLOADS = ['{', '{not json}', '{"id": ']


@pytest.mark.django_db
@pytest.mark.parametrize('payload', INVALID_JSON_PAYLOADS)
def test_login_2fa_invalid_webauthn_json_shows_invalid_code_message(client, user, payload):
    session = client.session
    session['eventyay_auth_2fa_user'] = user.pk
    session['eventyay_auth_2fa_time'] = int(time.time())
    session['webauthn_challenge'] = base64.b64encode(b'test-challenge').decode()
    session.save()

    response = client.post(reverse('auth.login.2fa'), {'token': payload})

    assert response.status_code == 302
    assert response.url == reverse('auth.login.2fa')
    assert [str(m) for m in get_messages(response.wsgi_request)] == ['Invalid code, please try again.']
    assert 'eventyay_auth_2fa_user' in client.session


@pytest.mark.django_db
@pytest.mark.parametrize('payload', INVALID_JSON_PAYLOADS)
def test_reauth_invalid_webauthn_json_does_not_error(authenticated_client, payload):
    session = authenticated_client.session
    session['webauthn_challenge'] = base64.b64encode(b'test-challenge').decode()
    session.save()

    response = authenticated_client.post(reverse('control:user.reauth'), {'webauthn': payload})

    assert response.status_code == 200
    assert 'eventyay_auth_login_time' not in authenticated_client.session
