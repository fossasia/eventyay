from decimal import Decimal
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from allauth.account.models import EmailAddress, EmailConfirmationHMAC
from django.test import Client
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import CartPosition, Product, Quota, User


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


def sign_up(client, email, next_url):
    response = client.post(
        f'{reverse("account_signup")}?next={quote(next_url)}',
        {'email': email, 'password1': PASSWORD, 'password2': PASSWORD},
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
