from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlsplit

import pytest
from allauth.account.models import EmailAddress, EmailConfirmationHMAC
from bs4 import BeautifulSoup
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Event, Order, Organizer, Product, Quota, User


pytestmark = pytest.mark.django_db


@pytest.fixture
def ticket(event, settings, allow_all_entitlements):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    event.tickets_published = True
    event.plugins = 'eventyay.plugins.manualpayment'
    event.save(update_fields=['tickets_published', 'plugins'])
    event.settings.set('payment_manual__enabled', True)
    event.settings.set('order_email_asked', True)
    event.settings.set('order_email_asked_twice', True)
    event.settings.set('attendee_emails_asked', True)
    with scope(event=event, organizer=event.organizer):
        product = Product.objects.create(
            event=event, name='Conference pass', default_price=Decimal('12.00'), admission=True
        )
        quota = Quota.objects.create(event=event, name='Conference passes', size=10)
        quota.products.add(product)
    return product


def open_questions(client, event, ticket):
    event_url = f'/{event.organizer.slug}/{event.slug}/'
    assert client.post(f'{event_url}cart/add', {f'item_{ticket.pk}': '1'}, secure=True).status_code == 302
    questions_url = f'{event_url}checkout/questions/'
    response = client.get(questions_url, secure=True)
    assert response.status_code == 200
    return event_url, questions_url, BeautifulSoup(response.content, 'html.parser')


def place_order(client, event_url, event):
    response = client.post(f'{event_url}checkout/payment/', {'payment': 'manual'}, secure=True)
    assert response.status_code == 302
    response = client.post(f'{event_url}checkout/confirm/', secure=True)
    assert response.status_code == 302
    assert '/pay/' in response.url
    response = client.get(response.url, secure=True, follow=True)
    assert response.status_code == 200
    with scope(event=event, organizer=event.organizer):
        order = event.orders.get()
        assert order.payments.get().provider == 'manual'
    assert response.request['PATH_INFO'] == f'{event_url}order/{order.code}/{order.secret}/'
    assert response.request['QUERY_STRING'] == 'thanks=yes'
    return order


def test_signed_in_checkout_uses_account_email_with_editable_attendee_email(client, user, event, ticket):
    client.force_login(user)
    event_url, questions_url, fields = open_questions(client, event, ticket)
    assert fields.select_one('input[name=email][disabled]')['value'] == user.email
    assert fields.select_one('input[name=email_repeat]') is None
    attendee = fields.select_one('input[name$=attendee_email]')
    assert attendee is not None
    assert not attendee.has_attr('disabled')
    assert client.post(
        questions_url,
        {'email': 'finance@example.com', attendee['name']: 'colleague@example.com'},
        secure=True,
    ).status_code == 302

    session = client.session
    cart = session['carts'][session[f'current_cart_event_{event.pk}']]
    assert cart['email'] == user.email
    cart['email'] = 'stale@example.com'
    cart['contact_form_data']['email'] = 'stale@example.com'
    session.save()

    order = place_order(client, event_url, event)
    assert order.email == user.email
    with scope(event=event, organizer=event.organizer):
        assert order.positions.get().attendee_email == 'colleague@example.com'

    EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
    new_email = 'new-primary@example.com'
    EmailAddress.objects.create(user=user, email=new_email, verified=True)
    order_url = f'{event_url}order/{order.code}/{order.secret}/'
    assert client.post(
        reverse('eventyay_common:account.email'), {'email': new_email, 'action_primary': ''}, secure=True
    ).status_code == 302
    assert client.post(
        reverse('auth.login'), {'email': new_email, 'password': 'testpass123'}, secure=True
    ).status_code == 302
    response = client.get(f'{order_url}open/{order.email_confirm_hash()}/', secure=True, follow=True)
    assert response.status_code == 200
    assert response.request['PATH_INFO'] == order_url
    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
        assert order.email == new_email
        assert order.positions.get().attendee_email == 'colleague@example.com'


def test_guest_order_is_accessible_after_registering_with_same_email(client, event, ticket):
    event.settings.set('require_registered_account_for_tickets', False)
    event_url, questions_url, fields = open_questions(client, event, ticket)
    assert not fields.select_one('input[name=email]').has_attr('disabled')
    assert fields.select_one('input[name=email_repeat]') is not None
    email = 'guest@example.com'
    assert client.post(questions_url, {'email': email, 'email_repeat': email}, secure=True).status_code == 302
    order = place_order(client, event_url, event)
    assert order.email == email

    client.post(
        reverse('account_signup'),
        {'email': email, 'password1': 'unique-password-776!', 'password2': 'unique-password-776!'},
        secure=True,
    )
    user = User.objects.get(email=email)
    address = EmailAddress.objects.get(user=user, email=email)
    assert not address.verified
    confirmation_url = reverse('account_confirm_email', args=[EmailConfirmationHMAC(address).key])
    assert client.post(confirmation_url, secure=True).status_code == 302
    address.refresh_from_db()
    assert address.verified
    assert client.post(
        reverse('auth.login'), {'email': email, 'password': 'unique-password-776!'}, secure=True
    ).status_code == 302
    assert order.code in client.get(reverse('eventyay_common:orders'), secure=True).content.decode()
    assert client.get(f'{event_url}order/{order.code}/{order.secret}/', secure=True).status_code == 200


@pytest.mark.parametrize('verified', (True, False))
def test_primary_email_change_only_moves_orders_to_verified_address(client, event, user, settings, verified):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    organizer = Organizer.objects.create(name='Other organizer', slug='other-organizer')
    other_event = Event.objects.create(
        organizer=organizer, name='Other event', slug='other-event', date_from=now() + timedelta(days=30)
    )
    EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
    new_email = 'new-primary@example.com'
    EmailAddress.objects.create(user=user, email=new_email, verified=verified)
    old_email = user.email
    for shop in (event, other_event):
        with scope(event=shop, organizer=shop.organizer):
            Order.objects.create(event=shop, email=user.email.upper(), total=Decimal('0.00'))
            Order.objects.create(event=shop, email='other-buyer@example.com', total=Decimal('0.00'))

    client.force_login(user)
    response = client.post(
        reverse('eventyay_common:account.email'), {'email': new_email, 'action_primary': ''}, secure=True
    )
    assert response.status_code == 302
    assert urlsplit(response.url).path == reverse('eventyay_common:account.email')
    user.refresh_from_db()
    assert user.email == (new_email if verified else old_email)
    for shop in (event, other_event):
        with scope(event=shop, organizer=shop.organizer):
            expected_contact = new_email if verified else old_email.upper()
            assert set(shop.orders.values_list('email', flat=True)) == {expected_contact, 'other-buyer@example.com'}
