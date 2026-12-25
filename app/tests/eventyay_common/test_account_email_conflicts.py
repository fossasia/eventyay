import pytest
from allauth.account.models import EmailAddress, EmailConfirmationHMAC
from django.contrib import messages
from django.core import mail
from django.db import IntegrityError
from django.urls import reverse

from eventyay.base.models import User


pytestmark = pytest.mark.django_db


def _create_user(email: str, *, verified: bool = False, create_email_address: bool = True) -> User:
    user = User.objects.create_user(email=email, password='test-password-123!')
    if create_email_address:
        EmailAddress.objects.create(user=user, email=user.email, verified=verified, primary=True)
    return user


@pytest.mark.parametrize('create_owner_email_row', (True, False))
def test_add_email_rejects_other_accounts_unverified_primary_email(client, create_owner_email_row):
    alice = _create_user('alice@example.com', verified=False, create_email_address=create_owner_email_row)
    bob = _create_user('bob@example.com', verified=True)

    mail.outbox.clear()
    client.force_login(bob)
    response = client.post(
        reverse('eventyay_common:account.email'),
        {'email': 'ALICE@example.com', 'action_add': ''},
        secure=True,
    )

    assert response.status_code == 200
    assert response.context['form'].errors['email']
    assert not EmailAddress.objects.filter(user=bob, email__iexact='alice@example.com').exists()
    assert mail.outbox == []
    alice.refresh_from_db()
    bob.refresh_from_db()
    assert alice.email == 'alice@example.com'
    assert bob.email == 'bob@example.com'


def test_add_email_rejects_other_accounts_verified_secondary_email(client):
    alice = _create_user('alice@example.com', verified=True)
    EmailAddress.objects.create(user=alice, email='alice-secondary@example.com', verified=True, primary=False)
    bob = _create_user('bob@example.com', verified=True)

    client.force_login(bob)
    response = client.post(
        reverse('eventyay_common:account.email'),
        {'email': 'alice-secondary@example.com', 'action_add': ''},
        secure=True,
    )

    assert response.status_code == 200
    assert response.context['form'].errors['email']
    assert not EmailAddress.objects.filter(user=bob, email__iexact='alice-secondary@example.com').exists()


def test_original_account_can_request_and_complete_verification_despite_existing_conflict(client):
    alice = _create_user('alice@example.com', verified=False)
    bob = _create_user('bob@example.com', verified=False)
    bob_conflict = EmailAddress.objects.create(user=bob, email='alice@example.com', verified=False, primary=False)

    mail.outbox.clear()
    client.force_login(alice)
    resend_response = client.post(
        reverse('eventyay_common:account.email'),
        {'email': 'alice@example.com', 'action_send': ''},
        secure=True,
    )
    assert resend_response.status_code == 302
    assert len(mail.outbox) == 1

    alice_address = EmailAddress.objects.get(user=alice, email='alice@example.com')
    confirm_url = reverse('account_confirm_email', args=[EmailConfirmationHMAC(alice_address).key])

    get_response = client.get(confirm_url, secure=True)
    assert get_response.status_code == 200
    assert f'action="{confirm_url}"' in get_response.content.decode()

    post_response = client.post(confirm_url, secure=True)
    assert post_response.status_code == 302

    alice_address.refresh_from_db()
    bob_conflict.refresh_from_db()
    alice.refresh_from_db()
    bob.refresh_from_db()
    assert alice_address.verified is True
    assert alice_address.primary is True
    assert alice.email == 'alice@example.com'
    assert bob.email == 'bob@example.com'
    assert bob_conflict.verified is False
    assert bob_conflict.primary is False


def test_confirm_email_rejects_existing_conflict_with_other_accounts_unverified_primary(client):
    alice = _create_user('alice@example.com', verified=False)
    bob = _create_user('bob@example.com', verified=False)
    bob_conflict = EmailAddress.objects.create(user=bob, email='alice@example.com', verified=False, primary=False)

    confirm_url = reverse('account_confirm_email', args=[EmailConfirmationHMAC(bob_conflict).key])
    client.force_login(bob)

    get_response = client.get(confirm_url, secure=True)
    assert get_response.status_code == 200
    assert f'action="{confirm_url}"' not in get_response.content.decode()
    assert 'already confirmed by a different account' in get_response.content.decode()

    post_response = client.post(confirm_url, secure=True, follow=True)
    assert post_response.status_code == 200
    assert any(m.level == messages.ERROR for m in post_response.context['messages'])

    bob_conflict.refresh_from_db()
    alice_address = EmailAddress.objects.get(user=alice, email='alice@example.com')
    alice.refresh_from_db()
    bob.refresh_from_db()
    assert bob_conflict.verified is False
    assert bob_conflict.primary is False
    assert alice_address.verified is False
    assert alice_address.primary is True
    assert alice.email == 'alice@example.com'
    assert bob.email == 'bob@example.com'


def test_make_primary_detects_conflict_and_shows_validation_message(client):
    alice = _create_user('alice@example.com', verified=False)
    bob = _create_user('bob@example.com', verified=False)
    bob_conflict = EmailAddress.objects.create(user=bob, email='alice@example.com', verified=False, primary=False)

    client.force_login(bob)
    response = client.post(
        reverse('eventyay_common:account.email'),
        {'email': 'alice@example.com', 'action_primary': ''},
        secure=True,
        follow=True,
    )

    assert response.status_code == 200
    assert any(m.level == messages.ERROR for m in response.context['messages'])
    assert 'A user is already registered with this email address.' in response.content.decode()

    alice.refresh_from_db()
    bob.refresh_from_db()
    bob_primary = EmailAddress.objects.get(user=bob, email='bob@example.com')
    bob_conflict.refresh_from_db()
    assert alice.email == 'alice@example.com'
    assert bob.email == 'bob@example.com'
    assert bob_primary.primary is True
    assert bob_conflict.primary is False
    assert bob_conflict.verified is False


def test_resend_verification_blocks_existing_conflicting_email(client):
    _alice = _create_user('alice@example.com', verified=False)
    bob = _create_user('bob@example.com', verified=False)
    EmailAddress.objects.create(user=bob, email='alice@example.com', verified=False, primary=False)

    mail.outbox.clear()
    client.force_login(bob)
    response = client.post(
        reverse('eventyay_common:account.email'),
        {'email': 'alice@example.com', 'action_send': ''},
        secure=True,
        follow=True,
    )

    assert response.status_code == 200
    assert any(m.level == messages.ERROR for m in response.context['messages'])
    assert mail.outbox == []


def test_confirm_email_handles_concurrent_integrity_error_cleanly(client, mocker):
    bob = _create_user('bob@example.com', verified=True)
    bob_secondary = EmailAddress.objects.create(user=bob, email='race@example.com', verified=False, primary=False)
    confirm_url = reverse('account_confirm_email', args=[EmailConfirmationHMAC(bob_secondary).key])

    mocker.patch(
        'allauth.account.adapter.DefaultAccountAdapter.confirm_email',
        side_effect=IntegrityError('unique_verified_email'),
    )
    client.force_login(bob)
    response = client.post(confirm_url, secure=True, follow=True)

    assert response.status_code == 200
    assert any(m.level == messages.ERROR for m in response.context['messages'])
    bob_secondary.refresh_from_db()
    assert bob_secondary.verified is False


def test_make_primary_handles_concurrent_integrity_error_cleanly(client, mocker):
    bob = _create_user('bob@example.com', verified=False)
    bob_secondary = EmailAddress.objects.create(user=bob, email='race@example.com', verified=False, primary=False)

    mocker.patch(
        'allauth.account.views.EmailView._action_primary',
        side_effect=IntegrityError('unique_user_email'),
    )
    client.force_login(bob)
    response = client.post(
        reverse('eventyay_common:account.email'),
        {'email': 'race@example.com', 'action_primary': ''},
        secure=True,
        follow=True,
    )

    assert response.status_code == 200
    assert any(m.level == messages.ERROR for m in response.context['messages'])
    assert 'A user is already registered with this email address.' in response.content.decode()
    bob.refresh_from_db()
    bob_secondary.refresh_from_db()
    assert bob.email == 'bob@example.com'
    assert bob_secondary.primary is False
