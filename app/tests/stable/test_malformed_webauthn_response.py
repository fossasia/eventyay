"""A security key response that can't be read counts as a failed key, not a server error."""

import time

import pytest
from django.urls import reverse

from eventyay.base.models import WebAuthnDevice


MALFORMED_RESPONSES = [
    '{',
    '{not json}',
    '{"id": ',
    '{"id": "\\u0000"}',
    '{"id": "\\ud800"}',
    pytest.param('{"id":' * 100000, id='deeply nested'),
]


@pytest.mark.django_db
@pytest.mark.parametrize('token', MALFORMED_RESPONSES)
def test_2fa_login_shows_invalid_code(client, user, token):
    session = client.session
    session['eventyay_auth_2fa_user'] = user.pk
    session['eventyay_auth_2fa_time'] = str(int(time.time()))
    session.save()
    url = reverse('auth.login.2fa')
    client.get(url)
    assert 'webauthn_challenge' in client.session

    response = client.post(url, {'token': token}, follow=True)

    assert response.redirect_chain == [(url, 302)]
    assert 'Invalid code, please try again.' in response.content.decode()
    assert '_auth_user_id' not in client.session


@pytest.mark.django_db
@pytest.mark.parametrize('token', [*MALFORMED_RESPONSES, '{"id": "unknown"}'])
def test_reauth_treats_it_like_an_unknown_key(authenticated_client, token):
    url = reverse('control:user.reauth')
    authenticated_client.get(url)
    assert 'webauthn_challenge' in authenticated_client.session

    response = authenticated_client.post(url, {'webauthn': token, 'password': 'testpass123'})

    assert response.status_code == 200
    assert 'This combination of credentials is not known to our system.' in response.content.decode()
    assert 'eventyay_auth_login_time' not in authenticated_client.session


@pytest.mark.django_db
def test_missing_id_with_two_pending_keys(authenticated_client, user):
    for name in ('one', 'two'):
        WebAuthnDevice.objects.create(user=user, name=name, confirmed=False)
    session = authenticated_client.session
    session['webauthn_challenge'] = 'AAAA'
    session['eventyay_auth_2fa_user'] = user.pk
    session['eventyay_auth_2fa_time'] = str(int(time.time()))
    session.save()

    assert authenticated_client.post(reverse('control:user.reauth'), {'webauthn': '{}'}).status_code == 200
    response = authenticated_client.post(reverse('auth.login.2fa'), {'token': '{}'}, follow=True)
    assert 'Invalid code, please try again.' in response.content.decode()
