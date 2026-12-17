import re
from decimal import Decimal
from urllib.parse import urlsplit

import pytest
from allauth.account.models import EmailAddress, EmailConfirmationHMAC
from bs4 import BeautifulSoup
from django.core import mail
from django.test import Client
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import CartPosition, Event, Product, Quota, User


pytestmark = pytest.mark.django_db

CONFIRM_LINK_RE = re.compile(r'https?://[^/\s]+(/accounts/confirm-email/[^\s]+)')


@pytest.fixture
def free_ticket(event, settings, allow_all_entitlements):
    """Create a public event with a free ticket and default login-required checkout."""
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    event.tickets_published = True
    event.save(update_fields=['tickets_published'])
    with scope(event=event, organizer=event.organizer):
        product = Product.objects.create(
            event=event,
            name='Free admission',
            default_price=Decimal('0.00'),
            admission=True,
        )
        quota = Quota.objects.create(event=event, name='Free passes', size=10)
        quota.products.add(product)
    return product


def add_ticket_to_cart(client: Client, event: Event, product: Product) -> tuple[str, str, list[tuple]]:
    """Add one ticket to the session cart and return (event_url, cart_id, positions)."""
    event_url = f'/{event.organizer.slug}/{event.slug}/'
    response = client.post(f'{event_url}cart/add', {f'item_{product.pk}': '1'}, secure=True)
    assert response.status_code == 302
    cart_id = client.session[f'current_cart_event_{event.pk}']
    with scope(event=event, organizer=event.organizer):
        positions = list(
            CartPosition.objects.filter(event=event, cart_id=cart_id).values_list('pk', 'product_id', 'expires')
        )
    assert len(positions) == 1
    return event_url, cart_id, positions


def extract_confirmation_path() -> str:
    """Extract the email confirmation path from the single outbox verification message."""
    assert len(mail.outbox) == 1
    match = CONFIRM_LINK_RE.search(mail.outbox[0].body)
    assert match is not None
    return match.group(1)


def test_signup_from_checkout_returns_to_checkout_after_email_confirmation(client, event, free_ticket):
    """Signing up during checkout preserves `next` through email verification and keeps the cart."""
    event_url, cart_id, initial_positions = add_ticket_to_cart(client, event, free_ticket)
    checkout_start = f'{event_url}checkout/start'

    # Unauthenticated checkout redirects to login with `next` set to checkout start.
    response = client.get(checkout_start, secure=True)
    assert response.status_code == 302
    login_url = response['Location']
    assert urlsplit(login_url).path == reverse('auth.login')
    assert urlsplit(login_url).query == f'next={checkout_start.replace("/", "%2F")}'

    # Login page links to signup preserving `next`.
    login_page = client.get(login_url, secure=True)
    assert login_page.status_code == 200
    soup = BeautifulSoup(login_page.content, 'html.parser')
    signup_link = soup.select_one(f'a[href^="{reverse("account_signup")}"]')
    assert signup_link is not None
    assert f'next={checkout_start.replace("/", "%2F")}' in signup_link['href']

    # Signup page renders the hidden `next` input.
    signup_page = client.get(signup_link['href'], secure=True)
    assert signup_page.status_code == 200
    signup_soup = BeautifulSoup(signup_page.content, 'html.parser')
    next_input = signup_soup.select_one('input[name="next"]')
    assert next_input is not None
    assert next_input['value'] == checkout_start

    # Validation errors on signup keep the hidden `next` input for the retry submission.
    email = 'new-attendee@example.com'
    invalid_signup = client.post(
        reverse('account_signup'),
        {
            'email': email,
            'password1': 'StrongPass!9876',
            'password2': 'Mismatch!9876',
            'next': checkout_start,
        },
        secure=True,
    )
    assert invalid_signup.status_code == 200
    retry_soup = BeautifulSoup(invalid_signup.content, 'html.parser')
    retry_next_input = retry_soup.select_one('input[name="next"]')
    assert retry_next_input is not None
    assert retry_next_input['value'] == checkout_start

    # Submit valid signup; user stays unverified and is directed to verification-sent page.
    signup_resp = client.post(
        reverse('account_signup'),
        {
            'email': email,
            'password1': 'StrongPass!9876',
            'password2': 'StrongPass!9876',
            'next': checkout_start,
        },
        secure=True,
    )
    assert signup_resp.status_code == 302
    assert urlsplit(signup_resp['Location']).path == reverse('account_email_verification_sent')

    # Confirm email using the link sent in the verification email.
    confirm_path = extract_confirmation_path()
    assert client.get(confirm_path, secure=True).status_code == 200

    confirm_resp = client.post(confirm_path, secure=True)
    assert confirm_resp.status_code == 302
    assert confirm_resp['Location'] == checkout_start

    user = User.objects.get(email=email)
    assert client.session['_auth_user_id'] == str(user.pk)
    assert EmailAddress.objects.get(user=user, email=email).verified

    # Following the redirect lands on checkout step 1 with the cart reservation intact.
    checkout_resp = client.get(confirm_resp['Location'], secure=True, follow=True)
    assert checkout_resp.status_code == 200
    assert checkout_resp.request['PATH_INFO'] == f'{event_url}checkout/questions/'
    assert client.session[f'current_cart_event_{event.pk}'] == cart_id
    with scope(event=event, organizer=event.organizer):
        current_positions = list(
            CartPosition.objects.filter(event=event, cart_id=cart_id).values_list('pk', 'product_id', 'expires')
        )
    assert current_positions == initial_positions


def test_existing_account_login_from_checkout_returns_to_checkout(client, user, event, free_ticket):
    """Signing in with an existing verified account during checkout still returns to checkout."""
    EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
    event_url, cart_id, initial_positions = add_ticket_to_cart(client, event, free_ticket)
    checkout_start = f'{event_url}checkout/start'

    response = client.get(checkout_start, secure=True)
    assert response.status_code == 302
    login_url = response['Location']

    login_resp = client.post(
        login_url,
        {'email': user.email, 'password': 'testpass123'},
        secure=True,
    )
    assert login_resp.status_code == 302
    assert login_resp['Location'] == checkout_start

    checkout_resp = client.get(login_resp['Location'], secure=True, follow=True)
    assert checkout_resp.status_code == 200
    assert checkout_resp.request['PATH_INFO'] == f'{event_url}checkout/questions/'
    assert client.session[f'current_cart_event_{event.pk}'] == cart_id
    with scope(event=event, organizer=event.organizer):
        current_positions = list(
            CartPosition.objects.filter(event=event, cart_id=cart_id).values_list('pk', 'product_id', 'expires')
        )
    assert current_positions == initial_positions


@pytest.mark.parametrize(
    'unsafe_next',
    [
        'https://evil.example/phish',
        '//evil.example/phish',
        'javascript:alert(1)',
        '/\\evil.example',
    ],
)
def test_signup_email_confirmation_rejects_unsafe_next_redirect(client, settings, unsafe_next):
    """Unsafe `next` targets on signup are ignored after email confirmation."""
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    email = 'safe-redirect@example.com'

    signup_resp = client.post(
        reverse('account_signup'),
        {
            'email': email,
            'password1': 'StrongPass!9876',
            'password2': 'StrongPass!9876',
            'next': unsafe_next,
        },
        secure=True,
    )
    assert signup_resp.status_code == 302

    confirm_path = extract_confirmation_path()
    confirm_resp = client.post(confirm_path, secure=True)
    assert confirm_resp.status_code == 302
    assert confirm_resp['Location'] == reverse('auth.login')

    followed = client.get(confirm_resp['Location'], secure=True)
    assert followed.status_code == 302
    assert followed['Location'] == reverse('eventyay_common:dashboard')


def test_cross_session_email_confirmation_does_not_auto_login(client, settings):
    """Confirming an email in a separate session verifies the address without logging in."""
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    email = 'cross-session@example.com'

    client.post(
        reverse('account_signup'),
        {
            'email': email,
            'password1': 'StrongPass!9876',
            'password2': 'StrongPass!9876',
            'next': '/common/orders/',
        },
        secure=True,
    )
    confirm_path = extract_confirmation_path()

    other_client = client.__class__()
    confirm_resp = other_client.post(confirm_path, secure=True)
    assert confirm_resp.status_code == 302
    assert confirm_resp['Location'] == reverse('auth.login')
    assert '_auth_user_id' not in other_client.session
    assert EmailAddress.objects.get(email=email).verified


def test_authenticated_secondary_email_confirmation_redirects_to_email_settings(client, user, settings):
    """Logged-in users confirming an additional email still land on account email settings."""
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
    secondary = EmailAddress.objects.create(user=user, email='secondary@example.com', verified=False)
    client.force_login(user)

    confirm_url = reverse('account_confirm_email', args=[EmailConfirmationHMAC(secondary).key])
    response = client.post(confirm_url, secure=True)
    assert response.status_code == 302
    assert response['Location'] == settings.ACCOUNT_EMAIL_CONFIRMATION_AUTHENTICATED_REDIRECT_URL
    secondary.refresh_from_db()
    assert secondary.verified
