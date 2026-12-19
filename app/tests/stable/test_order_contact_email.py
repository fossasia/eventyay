import json
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlsplit

import pytest
from allauth.account.models import EmailAddress, EmailConfirmationHMAC
from bs4 import BeautifulSoup
from django.db import transaction
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Event, Order, Organizer, Product, Quota, User
from eventyay.base.services.orders import ORDER_ACCOUNT_ID_HEADER, OrderChangeManager, perform_order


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


def test_signed_in_checkout_uses_account_email_with_editable_attendee_email(client, user, event, ticket, mocker):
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

    enqueue = mocker.spy(perform_order, 'apply_async')
    order = place_order(client, event_url, event)
    assert enqueue.call_args.kwargs['headers'] == {ORDER_ACCOUNT_ID_HEADER: user.pk}
    assert 'account_id' not in enqueue.call_args.kwargs['kwargs']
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
    client.logout()
    assert client.post(
        reverse('auth.login'), {'email': new_email, 'password': 'testpass123'}, secure=True
    ).status_code == 302
    assert client.session['_auth_user_id'] == str(user.pk)
    response = client.get(f'{order_url}open/{order.email_confirm_hash()}/', secure=True, follow=True)
    assert response.status_code == 200
    assert response.request['PATH_INFO'] == order_url
    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
        assert order.email == new_email
        assert order.meta_info_data['contact_form_data']['email'] == new_email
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

    signup_response = client.post(
        reverse('account_signup'),
        {'email': email, 'password1': 'unique-password-776!', 'password2': 'unique-password-776!'},
        secure=True,
        follow=True,
    )
    assert signup_response.request['PATH_INFO'] == reverse('account_email_verification_sent')
    sent_notice = f'Confirmation email sent to {email}.'
    signup_page = BeautifulSoup(signup_response.content, 'html.parser')
    assert sent_notice in [notice.get_text(strip=True) for notice in signup_page.select('.flash-message-text')]
    user = User.objects.get(email=email)
    address = EmailAddress.objects.get(user=user, email=email)
    assert not address.verified
    confirmation_url = reverse('account_confirm_email', args=[EmailConfirmationHMAC(address).key])
    confirmation_response = client.post(confirmation_url, secure=True, follow=True)
    assert confirmation_response.request['PATH_INFO'] == reverse('auth.login')
    confirmation_page = BeautifulSoup(confirmation_response.content, 'html.parser')
    notices = [notice.get_text(strip=True) for notice in confirmation_page.select('.flash-message-text')]
    assert f'You have confirmed {email}.' in notices
    assert sent_notice not in notices
    address.refresh_from_db()
    assert address.verified
    assert client.post(
        reverse('auth.login'), {'email': email, 'password': 'unique-password-776!'}, secure=True
    ).status_code == 302
    assert order.code in client.get(reverse('eventyay_common:orders'), secure=True).content.decode()
    assert client.get(f'{event_url}order/{order.code}/{order.secret}/', secure=True).status_code == 200


@pytest.mark.parametrize('verified', (True, False))
def test_primary_email_change_only_moves_orders_to_verified_address(
    client, event, user, settings, verified, mocker, django_capture_on_commit_callbacks,
):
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
    old_timestamps = {}
    for shop in (event, other_event):
        with scope(event=shop, organizer=shop.organizer):
            matching = Order.objects.create(event=shop, email=user.email.upper(), total=Decimal('0.00'))
            old_timestamps[shop.pk] = matching.last_modified
            Order.objects.create(event=shop, email='other-buyer@example.com', total=Decimal('0.00'))

    client.force_login(user)
    webhook = mocker.patch('eventyay.api.webhooks.notify_webhooks.run')
    notification = mocker.patch('eventyay.base.services.notifications.notify.run')
    mocker.patch('eventyay.base.models.cache.VersionedModel._set_cache_version_sync')
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            reverse('eventyay_common:account.email'), {'email': new_email, 'action_primary': ''}, secure=True
        )
        webhook.assert_not_called()
        notification.assert_not_called()
    assert response.status_code == 302
    assert urlsplit(response.url).path == reverse('eventyay_common:account.email')
    user.refresh_from_db()
    assert user.email == (new_email if verified else old_email)
    for shop in (event, other_event):
        with scope(event=shop, organizer=shop.organizer):
            expected_contact = new_email if verified else old_email.upper()
            assert set(shop.orders.values_list('email', flat=True)) == {expected_contact, 'other-buyer@example.com'}
            order = shop.orders.get(email=expected_contact)
            logs = order.all_logentries().filter(action_type='eventyay.event.order.contact.changed')
            if verified:
                assert order.last_modified > old_timestamps[shop.pk]
                log = logs.get()
                assert log.user_id == user.pk
                assert log.json_data == {'old_email': old_email.upper(), 'new_email': new_email}
                webhook.assert_any_call(log.pk)
                notification.assert_any_call(log.pk)
            else:
                assert not logs.exists()


def test_price_change_preserves_new_order_contact_email(event, ticket, user):
    old_email = user.email
    new_email = 'new-primary@example.com'
    with scope(event=event, organizer=event.organizer):
        order = Order.objects.create(
            event=event,
            email=old_email,
            total=Decimal('12.00'),
            status=Order.STATUS_PENDING,
            meta_info=json.dumps({'contact_form_data': {'email': old_email}}),
        )
        position = order.all_positions.create(product=ticket, price=order.total)
        manager = OrderChangeManager(order, notify=False)
        manager.change_price(position, Decimal('15.00'))
        Order.objects.filter(pk=order.pk).update(
            email=new_email, meta_info=json.dumps({'contact_form_data': {'email': new_email}}),
        )

        manager.commit(check_quotas=False)

        order.refresh_from_db()
        assert order.total == Decimal('15.00')
        assert order.email == new_email
        assert order.meta_info_data['contact_form_data']['email'] == new_email


@pytest.mark.parametrize('from_header', (True, False))
def test_order_task_accepts_account_id_from_header_or_queued_keyword(event, user, mocker, from_header):
    create = mocker.patch('eventyay.base.services.orders._perform_order', return_value=42)
    options = (
        {'headers': {ORDER_ACCOUNT_ID_HEADER: user.pk}}
        if from_header
        else {'kwargs': {'account_id': user.pk}}
    )
    result = perform_order.apply(args=(event.pk, 'manual', []), **options)

    assert result.get() == 42
    assert create.call_args.kwargs['account_id'] == user.pk


def test_add_account_email_sends_confirmation_outside_primary_change_transaction(client, user, settings, mocker):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    new_email = 'new-primary@example.com'
    transaction_depth = len(transaction.get_connection().atomic_blocks)

    def check_confirmation(*args, **kwargs):
        assert len(transaction.get_connection().atomic_blocks) == transaction_depth
        assert EmailAddress.objects.filter(user=user, email=new_email, verified=False).exists()

    confirmation = mocker.patch(
        'eventyay.eventyay_common.adapter.CustomAccountAdapter.send_confirmation_mail',
        side_effect=check_confirmation,
    )
    client.force_login(user)
    response = client.post(
        reverse('eventyay_common:account.email'), {'email': new_email, 'action_add': ''}, secure=True
    )

    assert response.status_code == 302
    confirmation.assert_called_once()


def test_primary_email_change_records_malformed_meta_info_skip(
    client, event, user, caplog, mocker
):
    EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
    new_email = 'new-primary@example.com'
    EmailAddress.objects.create(user=user, email=new_email, verified=True)
    old_email = user.email
    with scope(event=event, organizer=event.organizer):
        order = Order.objects.create(event=event, email=old_email, total=Decimal('0.00'), meta_info='{broken-json')

    client.force_login(user)
    mocker.patch('eventyay.api.webhooks.notify_webhooks.run')
    mocker.patch('eventyay.base.services.notifications.notify.run')
    mocker.patch('eventyay.base.models.cache.VersionedModel._set_cache_version_sync')
    with caplog.at_level('WARNING'):
        response = client.post(
            reverse('eventyay_common:account.email'), {'email': new_email, 'action_primary': ''}, secure=True
        )

    assert response.status_code == 302
    with scope(event=event, organizer=event.organizer):
        order.refresh_from_db()
        assert order.email == new_email
        assert order.meta_info == '{broken-json'
        log = order.all_logentries().filter(action_type='eventyay.event.order.contact.changed').get()
        assert log.json_data == {
            'old_email': old_email,
            'new_email': new_email,
            'meta_info_skipped': True,
        }
    assert f'Could not parse meta_info JSON for order {order.code}' in caplog.text
