import pytest
from allauth.account.models import EmailAddress, EmailConfirmationHMAC
from django.contrib import messages
from django.db import IntegrityError
from django.urls import reverse

from eventyay.base.models import User


pytestmark = pytest.mark.django_db


@pytest.fixture
def email_url(client, user, settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
    client.force_login(user)
    return reverse('eventyay_common:account.email')


def confirmation_url(address):
    return reverse('account_confirm_email', args=[EmailConfirmationHMAC(address).key])


@pytest.mark.parametrize('verified', [False, True])
def test_cannot_add_another_accounts_primary_email(client, user, email_url, mailoutbox, verified):
    owner = User.objects.create_user(email='owner@example.com')
    EmailAddress.objects.create(user=owner, email=owner.email, primary=True, verified=verified)

    response = client.post(email_url, {'email': 'Owner@Example.com', 'action_add': ''}, secure=True)

    assert response.status_code == 200
    assert response.context_data['form'].has_error('email', 'email_taken')
    assert not EmailAddress.objects.filter(user=user, email=owner.email).exists()
    assert not mailoutbox


def test_add_checks_user_email_even_without_an_allauth_address(client, email_url):
    owner = User.objects.create_user(email='owner@example.com')
    # A legacy sign-in address may predate normalization on save.
    User.objects.filter(pk=owner.pk).update(email='Owner@Example.com')

    response = client.post(email_url, {'email': owner.email, 'action_add': ''}, secure=True)

    assert response.status_code == 200
    assert response.context_data['form'].has_error('email', 'email_taken')


def test_confirmation_rechecks_the_account_on_the_link(client, user, email_url):
    email = 'pending@example.com'
    assert client.post(email_url, {'email': email, 'action_add': ''}, secure=True).status_code == 302
    pending = EmailAddress.objects.get(user=user, email=email)
    link = confirmation_url(pending)
    owner = User.objects.create_user(email=pending.email)
    primary = EmailAddress.objects.create(user=owner, email=owner.email, primary=True)

    # The mailbox owner opens the other account's outstanding link while logged in.
    client.force_login(owner)
    response = client.post(link, secure=True)

    assert response.status_code == 302
    assert any(message.level == messages.ERROR for message in messages.get_messages(response.wsgi_request))
    pending.refresh_from_db()
    assert not pending.verified
    assert client.post(confirmation_url(primary), secure=True).status_code == 302
    primary.refresh_from_db()
    assert primary.verified


def test_can_add_confirm_and_make_unused_email_primary(client, user, email_url, mailoutbox):
    email = 'available@example.com'
    assert client.post(email_url, {'email': email, 'action_add': ''}, secure=True).status_code == 302
    address = EmailAddress.objects.get(user=user, email=email)
    assert not address.verified
    assert [mail.to for mail in mailoutbox] == [[email]]

    assert client.post(confirmation_url(address), secure=True).status_code == 302
    address.refresh_from_db()
    assert address.verified
    assert not address.primary

    assert client.post(email_url, {'email': email, 'action_primary': ''}, secure=True).status_code == 302
    user.refresh_from_db()
    address.refresh_from_db()
    assert user.email == email
    assert address.primary


@pytest.mark.parametrize('race', [False, True])
def test_conflicting_primary_change_preserves_both_accounts(client, user, email_url, mocker, race):
    owner = User.objects.create_user(email='owner@example.com')
    EmailAddress.objects.create(user=owner, email=owner.email, primary=True)
    EmailAddress.objects.create(user=user, email=owner.email, verified=True)
    old_email = user.email
    set_primary = mocker.spy(EmailAddress, 'set_as_primary')
    if race:
        # Simulate a stale precheck, letting PostgreSQL enforce the actual unique constraint.
        mocker.patch('eventyay.eventyay_common.views.account.email.is_primary_email_elsewhere', return_value=False)

    response = client.post(email_url, {'email': owner.email, 'action_primary': ''}, secure=True)

    assert response.status_code == 302
    assert any(message.level == messages.ERROR for message in messages.get_messages(response.wsgi_request))
    assert set_primary.call_count == (1 if race else 0)
    assert response.wsgi_request.user.email == old_email
    user.refresh_from_db()
    owner.refresh_from_db()
    assert user.email == user.emailaddress_set.get(primary=True).email == old_email
    assert owner.email == owner.emailaddress_set.get(primary=True).email == 'owner@example.com'


def test_primary_change_propagates_other_unique_violations(client, user, email_url, mocker):
    address = EmailAddress.objects.create(user=user, email='available@example.com', verified=True)

    def duplicate_address():
        EmailAddress.objects.create(user=user, email=address.email)

    mocker.patch.object(EmailAddress, 'set_as_primary', side_effect=duplicate_address)
    with pytest.raises(IntegrityError):
        client.post(email_url, {'email': address.email, 'action_primary': ''}, secure=True)
