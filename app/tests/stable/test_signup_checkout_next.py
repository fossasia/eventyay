from decimal import Decimal
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from allauth.account.adapter import get_adapter
from allauth.account.models import EmailAddress, EmailConfirmationHMAC
from django.contrib import messages
from django.contrib.messages.storage.session import SessionStorage
from django.contrib.sessions.backends.db import SessionStore
from django.core.cache import cache
from django.http import HttpResponse
from django.test import Client, RequestFactory
from django.urls import reverse
from django_otp.oath import TOTP
from django_otp.plugins.otp_totp.models import TOTPDevice
from django_scopes import scope

from eventyay.base.models import CartPosition, Product, Quota, User
from eventyay.common.consts import KEY_LONG_SESSION, KEY_SOCIAL_KEEP_LOGGED_IN
from eventyay.helpers.jinja import email_confirmation_notices


pytestmark = pytest.mark.django_db

PASSWORD = 'unique-password-776!'


@pytest.fixture
def ticket(event, settings, allow_all_entitlements):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    event.tickets_published = True
    event.plugins = 'eventyay.plugins.manualpayment'
    event.save(update_fields=['tickets_published', 'plugins'])
    event.settings.set('payment_manual__enabled', True)
    event.settings.set('require_registered_account_for_tickets', True)
    with scope(event=event, organizer=event.organizer):
        product = Product.objects.create(event=event, name='Conference pass', default_price=Decimal('0.00'))
        quota = Quota.objects.create(event=event, name='Conference passes', size=10)
        quota.products.add(product)
    return product


def start_checkout(client, event, ticket):
    """Add a ticket to the cart and open checkout while signed out.

    Returns the checkout URL that the login page was given as ``next``.
    """
    event_url = f'/{event.organizer.slug}/{event.slug}/'
    assert client.post(f'{event_url}cart/add', {f'item_{ticket.pk}': '1'}, secure=True).status_code == 302
    response = client.get(f'{event_url}checkout/start', secure=True)
    assert response.status_code == 302
    login = urlsplit(response.url)
    assert login.path == reverse('auth.login')
    return parse_qs(login.query)['next'][0]


def sign_up(client, email, next_url, **extra_fields):
    response = client.post(
        f'{reverse("account_signup")}?next={quote(next_url)}',
        {'email': email, 'password1': PASSWORD, 'password2': PASSWORD, **extra_fields},
        secure=True,
    )
    assert response.status_code == 302
    address = EmailAddress.objects.get(user__email=email, email=email)
    assert not address.verified
    return reverse('account_confirm_email', args=[EmailConfirmationHMAC(address).key])


def cart_size(event):
    with scope(event=event, organizer=event.organizer):
        return CartPosition.objects.filter(event=event).count()


def test_signup_from_checkout_returns_to_checkout_after_confirming_email(client, event, ticket):
    checkout_url = start_checkout(client, event, ticket)
    confirmation_url = sign_up(client, 'new-buyer@example.com', checkout_url)

    response = client.post(confirmation_url, secure=True)

    assert response.status_code == 302
    assert response.url == checkout_url
    user = User.objects.get(email='new-buyer@example.com')
    assert int(client.session['_auth_user_id']) == user.pk
    assert cart_size(event) == 1
    response = client.get(checkout_url, secure=True)
    assert response.status_code == 302
    assert urlsplit(response.url).path != reverse('auth.login')


def test_confirming_email_in_another_browser_does_not_sign_in(client, event, ticket):
    checkout_url = start_checkout(client, event, ticket)
    confirmation_url = sign_up(client, 'new-buyer@example.com', checkout_url)
    other_browser = Client()

    response = other_browser.post(confirmation_url, secure=True)

    assert response.status_code == 302
    assert response.url != checkout_url
    assert '_auth_user_id' not in other_browser.session
    assert EmailAddress.objects.get(email='new-buyer@example.com').verified


def test_signup_ignores_unsafe_next_after_confirming_email(client, event, ticket):
    start_checkout(client, event, ticket)
    confirmation_url = sign_up(client, 'new-buyer@example.com', 'https://evil.example/steal')

    response = client.post(confirmation_url, secure=True)

    assert response.status_code == 302
    assert 'evil.example' not in response.url


def test_existing_user_login_from_checkout_still_returns_to_checkout(client, event, ticket, user):
    checkout_url = start_checkout(client, event, ticket)

    response = client.post(
        f'{reverse("auth.login")}?next={quote(checkout_url)}',
        {'email': user.email, 'password': 'testpass123'},
        secure=True,
    )

    assert response.status_code == 302
    assert response.url == checkout_url


def test_confirmation_login_asks_for_required_second_factor(client, event, ticket):
    checkout_url = start_checkout(client, event, ticket)
    confirmation_url = sign_up(client, 'new-buyer@example.com', checkout_url)
    User.objects.filter(email='new-buyer@example.com').update(require_2fa=True)

    response = client.post(confirmation_url, secure=True)

    assert response.status_code == 302
    target = urlsplit(response.url)
    assert target.path == reverse('auth.login.2fa')
    assert parse_qs(target.query)['next'] == [checkout_url]
    assert '_auth_user_id' not in client.session
    assert client.session['eventyay_auth_2fa_user'] == User.objects.get(email='new-buyer@example.com').pk


def test_confirmation_login_rejects_suspended_account(client, event, ticket):
    checkout_url = start_checkout(client, event, ticket)
    confirmation_url = sign_up(client, 'new-buyer@example.com', checkout_url)
    User.objects.filter(email='new-buyer@example.com').update(is_spam=True)

    response = client.post(confirmation_url, secure=True)

    assert response.status_code == 302
    assert urlsplit(response.url).path == reverse('auth.login')
    assert '_auth_user_id' not in client.session
    assert EmailAddress.objects.get(email='new-buyer@example.com').verified


def test_confirmation_login_sets_sso_cookie(client, event, ticket):
    checkout_url = start_checkout(client, event, ticket)
    confirmation_url = sign_up(client, 'new-buyer@example.com', checkout_url)

    response = client.post(confirmation_url, secure=True)

    assert response.url == checkout_url
    assert response.cookies['sso_token'].value


@pytest.mark.parametrize('ticked', [True, False])
def test_confirmation_login_keeps_signup_keep_logged_in_choice(client, event, ticket, settings, ticked):
    settings.EVENTYAY_LONG_SESSIONS = True
    checkout_url = start_checkout(client, event, ticket)
    extra = {'keep_logged_in': '1'} if ticked else {}
    confirmation_url = sign_up(client, 'new-buyer@example.com', checkout_url, **extra)

    client.post(confirmation_url, secure=True)

    assert client.session[KEY_LONG_SESSION] is ticked


def test_abandoned_social_login_does_not_override_checkout(client, event, ticket):
    checkout_url = start_checkout(client, event, ticket)
    session = client.session
    session['socialauth_next_url'] = '/common/account/general'
    session['oauth2_params'] = {'client_id': 'abandoned'}
    session.save()
    confirmation_url = sign_up(client, 'new-buyer@example.com', checkout_url)

    response = client.post(confirmation_url, secure=True)

    assert response.url == checkout_url
    assert 'socialauth_next_url' not in client.session
    assert 'oauth2_params' not in client.session


def test_suspended_account_does_not_keep_abandoned_social_login(client, event, ticket):
    checkout_url = start_checkout(client, event, ticket)
    session = client.session
    session['socialauth_next_url'] = '/common/account/general'
    session['oauth2_params'] = {'client_id': 'abandoned'}
    session[KEY_SOCIAL_KEEP_LOGGED_IN] = True
    session.save()
    confirmation_url = sign_up(client, 'new-buyer@example.com', checkout_url)
    User.objects.filter(email='new-buyer@example.com').update(is_spam=True)

    response = client.post(confirmation_url, secure=True)

    assert urlsplit(response.url).path == reverse('auth.login')
    assert '_auth_user_id' not in client.session
    for key in ('socialauth_next_url', 'oauth2_params', KEY_SOCIAL_KEEP_LOGGED_IN):
        assert key not in client.session


def current_totp_code(device):
    return f'{TOTP(device.bin_key, device.step, device.t0, device.digits, device.drift).token():06d}'


def sign_up_user_with_authenticator(client, event, ticket):
    checkout_url = start_checkout(client, event, ticket)
    confirmation_url = sign_up(client, 'new-buyer@example.com', checkout_url)
    user = User.objects.get(email='new-buyer@example.com')
    user.require_2fa = True
    user.save(update_fields=['require_2fa'])
    device = TOTPDevice.objects.create(user=user, confirmed=True, name='Authenticator')
    return checkout_url, confirmation_url, user, device


def test_second_factor_after_confirmation_returns_to_checkout(client, event, ticket):
    """Whole flow: sign up from checkout, confirm the email, enter the 2FA
    code, and land back on checkout signed in with the cart intact."""
    checkout_url, confirmation_url, user, device = sign_up_user_with_authenticator(client, event, ticket)

    response = client.post(confirmation_url, secure=True)
    assert '_auth_user_id' not in client.session
    twofa_url = response.url
    assert urlsplit(twofa_url).path == reverse('auth.login.2fa')
    assert client.get(twofa_url, secure=True).status_code == 200

    response = client.post(twofa_url, {'token': current_totp_code(device)}, secure=True)

    assert response.status_code == 302
    assert response.url == checkout_url
    assert response.cookies['sso_token'].value
    assert int(client.session['_auth_user_id']) == user.pk
    assert 'eventyay_auth_2fa_user' not in client.session
    assert cart_size(event) == 1
    response = client.get(checkout_url, secure=True)
    assert response.status_code == 302
    assert urlsplit(response.url).path != reverse('auth.login')


def test_wrong_second_factor_after_confirmation_does_not_sign_in(client, event, ticket):
    checkout_url, confirmation_url, _user, device = sign_up_user_with_authenticator(client, event, ticket)
    twofa_url = client.post(confirmation_url, secure=True).url
    wrong_code = f'{(int(current_totp_code(device)) + 1) % 1000000:06d}'

    response = client.post(twofa_url, {'token': wrong_code}, secure=True)

    assert response.status_code == 302
    target = urlsplit(response.url)
    assert target.path == reverse('auth.login.2fa')
    assert parse_qs(target.query)['next'] == [checkout_url]
    assert '_auth_user_id' not in client.session
    assert 'sso_token' not in response.cookies


def test_ordinary_login_with_second_factor_sets_sso_cookie(client, user):
    user.require_2fa = True
    user.save(update_fields=['require_2fa'])
    device = TOTPDevice.objects.create(user=user, confirmed=True, name='Authenticator')

    response = client.post(reverse('auth.login'), {'email': user.email, 'password': 'testpass123'}, secure=True)
    assert urlsplit(response.url).path == reverse('auth.login.2fa')
    assert 'sso_token' not in response.cookies

    response = client.post(response.url, {'token': current_totp_code(device)}, secure=True)

    assert response.status_code == 302
    assert int(client.session['_auth_user_id']) == user.pk
    assert response.cookies['sso_token'].value


@pytest.mark.parametrize('path', ['confirmation', 'ordinary login'])
def test_account_suspended_before_second_factor_is_not_signed_in(client, event, ticket, user, path):
    """An administrator may suspend the account between the first step and the
    2FA code. The right code must then not sign it in or set the SSO cookie."""
    if path == 'confirmation':
        _checkout_url, confirmation_url, account, device = sign_up_user_with_authenticator(client, event, ticket)
        twofa_url = client.post(confirmation_url, secure=True).url
    else:
        account = user
        account.require_2fa = True
        account.save(update_fields=['require_2fa'])
        device = TOTPDevice.objects.create(user=account, confirmed=True, name='Authenticator')
        twofa_url = client.post(
            reverse('auth.login'), {'email': account.email, 'password': 'testpass123'}, secure=True
        ).url
    assert urlsplit(twofa_url).path == reverse('auth.login.2fa')
    User.objects.filter(pk=account.pk).update(is_spam=True)

    response = client.post(twofa_url, {'token': current_totp_code(device)}, secure=True)

    assert response.status_code == 302
    assert urlsplit(response.url).path == reverse('auth.login')
    assert '_auth_user_id' not in client.session
    assert 'sso_token' not in response.cookies
    assert 'eventyay_auth_2fa_user' not in client.session


def test_confirmation_email_notice_shows_on_verify_page_not_at_checkout(client, event, ticket):
    # allauth skips the email and its notice if the same address signed up in the last few
    # minutes, and earlier tests here use this address. With a Redis cache (as in CI) that
    # cooldown carries over between tests.
    cache.clear()
    checkout_url = start_checkout(client, event, ticket)
    confirmation_url = sign_up(client, 'new-buyer@example.com', checkout_url)

    response = client.get(reverse('account_email_verification_sent'), secure=True)
    assert 'Confirmation email sent to new-buyer@example.com' in response.content.decode()

    response = client.post(confirmation_url, secure=True, follow=True)
    assert '/checkout/' in response.request['PATH_INFO']
    assert 'Confirmation email sent' not in response.content.decode()


def test_verify_page_leaves_other_messages_for_their_own_page():
    request = RequestFactory().get('/')
    request.session = SessionStore()
    request._messages = SessionStorage(request)
    messages.success(request, 'Password reset link sent.')
    get_adapter(request).add_message(
        request,
        messages.INFO,
        'account/messages/email_confirmation_sent.txt',
        {'email': 'new-buyer@example.com', 'login': False, 'signup': True},
    )

    notices = [str(message) for message in email_confirmation_notices(request)]
    request._messages.update(HttpResponse())

    assert len(notices) == 1
    assert 'Confirmation email sent to new-buyer@example.com' in notices[0]
    remaining = [str(message) for message in SessionStorage(request)]
    assert remaining == ['Password reset link sent.']
