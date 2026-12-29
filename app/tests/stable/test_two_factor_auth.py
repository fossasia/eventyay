"""Tests for the Two-Factor Authentication (2FA) account settings pages.

Covers device deletion, toggle switch status, enable/disable workflows,
and confirmation dialog rendering.
"""

import base64
import time
from unittest.mock import MagicMock, patch

import pytest
from bs4 import BeautifulSoup
from django.urls import reverse
from django_otp.plugins.otp_static.models import StaticDevice
from django_otp.plugins.otp_totp.models import TOTPDevice

from eventyay.base.models import User, WebAuthnDevice
from eventyay.common.consts import KEY_LAST_FORCE_LOGIN
from eventyay.helpers.u2f import websafe_decode, websafe_encode


@pytest.fixture
def recent_login_client(authenticated_client):
    """authenticated_client with KEY_LAST_FORCE_LOGIN seeded, satisfying RecentAuthenticationRequiredMixin."""
    session = authenticated_client.session
    session[KEY_LAST_FORCE_LOGIN] = int(time.time())
    session.save()
    return authenticated_client


@pytest.mark.django_db
@pytest.mark.parametrize('has_backup', [False, True])
def test_2fa_deletion_only_disables_2fa_after_last_device(recent_login_client, user, has_backup):
    if has_backup:
        TOTPDevice.objects.create(user=user, confirmed=True, name='Backup')
    user.require_2fa = True
    user.save()
    device = TOTPDevice.objects.create(user=user, confirmed=True, name='My Authenticator')
    url = reverse('eventyay_common:account.2fa.delete', kwargs={'devicetype': 'totp', 'device_id': device.pk})
    response = recent_login_client.get(url)

    assert response.status_code == 200
    soup = BeautifulSoup(response.content.decode(), 'html.parser')
    form = soup.select_one('form.form-horizontal')
    confirm_paragraph = form.find('p')
    assert 'My Authenticator' in confirm_paragraph.get_text()
    cancel_link = form.select_one('a.btn-cancel')
    assert cancel_link['href'] == reverse('eventyay_common:account.2fa')
    response = recent_login_client.post(url)
    assert response.status_code == 302
    assert response.url == reverse('eventyay_common:account.2fa')
    assert not TOTPDevice.objects.filter(pk=device.pk).exists()
    user.refresh_from_db()
    assert user.require_2fa is has_backup


def test_other_users_device_cannot_be_deleted(recent_login_client):
    other = User.objects.create_user(email='other@example.org')
    device = TOTPDevice.objects.create(user=other, confirmed=True, name='Private')
    url = reverse('eventyay_common:account.2fa.delete', kwargs={'devicetype': 'totp', 'device_id': device.pk})
    assert recent_login_client.post(url).status_code == 404
    assert TOTPDevice.objects.filter(pk=device.pk, user=other).exists()


@pytest.mark.django_db
def test_2fa_cannot_be_enabled_without_devices(recent_login_client, user):
    user.require_2fa = False
    user.save()
    url = reverse('eventyay_common:account.2fa')
    response = recent_login_client.get(url)

    assert response.status_code == 200
    soup = BeautifulSoup(response.content.decode(), 'html.parser')
    toggle = soup.select_one('.toggle-switch')
    assert toggle is not None
    assert toggle.has_attr('disabled')
    assert 'active' not in toggle.get('class', [])
    assert toggle['aria-label'].strip()
    response = recent_login_client.post(reverse('eventyay_common:account.2fa.enable'))
    assert response.status_code == 302
    assert response.url == url
    user.refresh_from_db()
    assert not user.require_2fa


@pytest.mark.django_db
@pytest.mark.parametrize('enabled', [True, False])
def test_2fa_toggle_submits_the_correct_action_with_a_confirmed_device(recent_login_client, user, enabled):
    TOTPDevice.objects.create(user=user, confirmed=True, name='Authenticator App')
    user.require_2fa = enabled
    user.save()
    url = reverse('eventyay_common:account.2fa')
    response = recent_login_client.get(url)
    assert response.status_code == 200

    soup = BeautifulSoup(response.content, 'html.parser')
    toggle = soup.select_one('button.toggle-switch')
    assert not toggle.has_attr('disabled')
    assert toggle['aria-label'].strip()
    assert ('active' in toggle['class']) is enabled
    if enabled:
        assert toggle['data-toggle'] == 'modal'
        dialog = soup.select_one(toggle['data-target'])
        assert dialog['role'] == 'dialog'
        form = dialog.find('form')
        assert form['action'] == reverse('eventyay_common:account.2fa.disable')
    else:
        assert toggle['type'] == 'submit'
        form = toggle.find_parent('form')
        assert form['action'] == reverse('eventyay_common:account.2fa.enable')

    assert form['method'] == 'post'
    assert form.select_one('button[type="submit"]') is not None
    response = recent_login_client.post(form['action'])
    assert response.status_code == 302
    assert response.url == url
    user.refresh_from_db()
    assert user.require_2fa is not enabled


@pytest.mark.django_db
def test_2fa_regeneration_replaces_old_emergency_codes_and_logs_action(recent_login_client, user):
    device = StaticDevice.objects.create(user=user, name='emergency')
    old_code = device.token_set.create(token='old-code')
    response = recent_login_client.post(reverse('eventyay_common:account.2fa.regenemergency'))

    assert response.status_code == 302
    codes = StaticDevice.objects.get(user=user, name='emergency').token_set
    assert codes.count() == 10
    assert not codes.filter(token=old_code.token).exists()
    entry = user.all_logentries.order_by('-datetime', '-id').first()
    assert entry.action_type == 'eventyay.user.settings.2fa.regenemergency'
    message = str(entry.display()).strip()
    assert message and entry.action_type not in message


def _start_webauthn_registration(client, user, seed_session=True):
    """Create an unconfirmed WebAuthn device and seed the session as the confirm page's GET does."""
    device = WebAuthnDevice.objects.create(user=user, name='Security key', confirmed=False)
    if seed_session:
        session = client.session
        session['webauthn_challenge'] = base64.b64encode(b'challenge').decode()
        session['webauthn_register_ukey'] = base64.b64encode(b'ukey').decode()
        session.save()
    url = reverse('eventyay_common:account.2fa.confirm.webauthn', kwargs={'device_id': device.pk})
    return device, url


def _verified_registration(credential_id=b'credential-id'):
    return MagicMock(credential_id=credential_id, credential_public_key=b'public-key', sign_count=0)


@pytest.mark.django_db
@pytest.mark.parametrize(
    'seed_session',
    [
        True,  # credential rejected by the webauthn library
        False,  # expired session, no challenge to verify against
    ],
)
def test_webauthn_confirm_failed_verification_keeps_device_unconfirmed(recent_login_client, user, seed_session):
    """Failures the narrowed handler is meant to catch still redirect back to the confirmation page."""
    device, url = _start_webauthn_registration(recent_login_client, user, seed_session=seed_session)

    response = recent_login_client.post(url, {'token': '{}'})

    assert response.status_code == 302
    assert response.url == url
    device.refresh_from_db()
    assert device.confirmed is False


@pytest.mark.django_db
def test_webauthn_confirm_does_not_swallow_errors_after_device_is_saved(recent_login_client, user):
    """Once the device is saved, a failure must not redirect to the confirmation page.

    That page only loads unconfirmed devices, so the user was told registration failed
    and then got a 404, while the device was actually registered.
    """
    device, url = _start_webauthn_registration(recent_login_client, user)

    with (
        patch('webauthn.verify_registration_response', return_value=_verified_registration()),
        patch.object(User, 'send_security_notice', side_effect=RuntimeError('mail backend down')),
        pytest.raises(RuntimeError, match='mail backend down'),
    ):
        recent_login_client.post(url, {'token': '{}'})

    device.refresh_from_db()
    assert device.confirmed is True


@pytest.mark.django_db
def test_webauthn_confirm_rejects_credential_already_registered(recent_login_client, user):
    """A credential id stored for another device must be detected as a duplicate."""
    other = User.objects.create_user(email='other@example.com', password='testpass123')
    WebAuthnDevice.objects.create(
        user=other, name='Existing key', confirmed=True, credential_id=websafe_encode(b'credential-id')
    )
    device, url = _start_webauthn_registration(recent_login_client, user)

    with patch('webauthn.verify_registration_response', return_value=_verified_registration(b'credential-id')):
        response = recent_login_client.post(url, {'token': '{}'})

    assert response.status_code == 302
    assert response.url == url
    device.refresh_from_db()
    assert device.confirmed is False


def test_websafe_encode_round_trips_bytes():
    """WebAuthn credential ids and keys are bytes; encoding them used to return None."""
    raw = b'\xfb\xef\xff\x01'  # needs padding and uses the URL-safe '-' and '_' characters
    encoded = websafe_encode(raw)

    assert encoded == '--__AQ'
    assert websafe_decode(encoded) == raw
