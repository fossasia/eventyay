from concurrent.futures import Future, ThreadPoolExecutor, wait
from time import monotonic

import pytest
from allauth.account.models import EmailAddress, EmailConfirmationHMAC
from django.apps import apps
from django.contrib import messages
from django.db import connection, connections, transaction
from django.test import Client
from django.urls import reverse

from eventyay.base.models import User
from eventyay.eventyay_common.services.email import EMAIL_UNAVAILABLE, lock_email


def post_email_claim(client: Client, url: str, data: dict[str, str]) -> list[str]:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout = '15s'")
        response = client.post(url, data, secure=True)
        assert response.status_code == 302
        return [str(msg) for msg in messages.get_messages(response.wsgi_request) if msg.level == messages.ERROR]
    finally:
        connections.close_all()


def wait_for_email_lock(request: Future[list[str]], expected_waiters: int) -> None:
    deadline = monotonic() + 10
    with connection.cursor() as cursor:
        while monotonic() < deadline:
            if wait([request], timeout=0.01).done:
                pytest.fail(f'Request finished without waiting for the email lock (errors={request.result()})')
            cursor.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted "
                'AND pg_backend_pid() = ANY(pg_blocking_pids(pid))'
            )
            if cursor.fetchone()[0] == expected_waiters:
                return
    pytest.fail(f'Expected {expected_waiters} requests waiting for the email lock')


@pytest.mark.skipif(connection.vendor != 'postgresql', reason='Requires PostgreSQL advisory locks.')
@pytest.mark.django_db(transaction=True, available_apps=[app.name for app in apps.get_app_configs()])
@pytest.mark.parametrize('winner', ['confirm', 'primary'])
def test_confirmation_and_primary_change_cannot_claim_the_same_email(settings, mocker, winner):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'
    mocker.patch('eventyay.base.models.cache.VersionedModel._set_cache_version_sync')
    email = 'pending@example.com'
    confirmer = User.objects.create_user(email='confirm@example.com')
    changer = User.objects.create_user(email='change@example.com')
    EmailAddress.objects.create(user=confirmer, email=confirmer.email, primary=True, verified=True)
    # Allauth allows an unverified primary change only if the account has no verified address.
    EmailAddress.objects.create(user=changer, email=changer.email, primary=True, verified=False)
    pending = EmailAddress.objects.create(user=confirmer, email=email)
    EmailAddress.objects.create(user=changer, email=email)

    confirm_client, primary_client = Client(), Client()
    confirm_client.force_login(confirmer)
    primary_client.force_login(changer)
    confirm = (confirm_client, reverse('account_confirm_email', args=[EmailConfirmationHMAC(pending).key]), {})
    primary = (primary_client, reverse('eventyay_common:account.email'), {'email': email, 'action_primary': ''})
    first, second = (confirm, primary) if winner == 'confirm' else (primary, confirm)

    # Queue both requests behind our lock in a known order, then let PostgreSQL serialize their writes.
    with ThreadPoolExecutor(max_workers=2) as executor:
        with transaction.atomic():
            lock_email(email)
            winning_request = executor.submit(post_email_claim, *first)
            wait_for_email_lock(winning_request, 1)
            losing_request = executor.submit(post_email_claim, *second)
            wait_for_email_lock(losing_request, 2)
        assert winning_request.result(timeout=10) == []
        assert losing_request.result(timeout=10) == [str(EMAIL_UNAVAILABLE)]

    confirmer.refresh_from_db()
    changer.refresh_from_db()
    pending.refresh_from_db()
    assert pending.verified == (winner == 'confirm')
    assert confirmer.email == confirmer.emailaddress_set.get(primary=True).email == 'confirm@example.com'
    expected = email if winner == 'primary' else 'change@example.com'
    assert changer.email == changer.emailaddress_set.get(primary=True).email == expected
    assert not changer.emailaddress_set.filter(verified=True).exists()
