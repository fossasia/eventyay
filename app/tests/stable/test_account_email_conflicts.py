import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from allauth.account.models import EmailAddress, EmailConfirmationHMAC
from django.apps import apps
from django.contrib import messages
from django.core import mail
from django.core.cache import caches
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, connections, transaction
from django.test import Client, override_settings
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import CachedFile, OrganizerRequest, SpeakerProfile, SubmissionType, User
from eventyay.base.services import talkimport as talkimport_service
from eventyay.base.services.email_claims import acquire_email_claim_lock
from eventyay.base.services.organizer_requests import review_request
from eventyay.base.services.talkimport import (
    ImportExecutionError,
    _import_speaker_row,
    _import_submission_row,
    _upsert_session_speaker,
    import_speakers,
    import_submissions,
)
from eventyay.eventyay_common.views.account.email import EmailAddressManagementView
from eventyay.person.forms.auth import EMAIL_ADDRESS_ERROR, LoginInfoForm
from eventyay.person.forms.profile import SpeakerProfileForm, get_email_address_error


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
    body = get_response.content.decode()
    assert f'action="{confirm_url}"' not in body
    assert 'already associated with a different account' in body
    assert 'already confirmed by a different account' not in body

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


def test_confirm_email_preserves_already_confirmed_message_for_verified_conflict(client):
    _alice = _create_user('alice@example.com', verified=True)
    bob = _create_user('bob@example.com', verified=False)
    bob_conflict = EmailAddress.objects.create(user=bob, email='alice@example.com', verified=False, primary=False)

    confirm_url = reverse('account_confirm_email', args=[EmailConfirmationHMAC(bob_conflict).key])
    client.force_login(bob)

    get_response = client.get(confirm_url, secure=True)
    assert get_response.status_code == 200
    body = get_response.content.decode()
    assert f'action="{confirm_url}"' not in body
    assert 'already confirmed by a different account' in body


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


def test_confirm_email_reraises_unrelated_integrity_error(client, mocker):
    bob = _create_user('bob@example.com', verified=True)
    bob_secondary = EmailAddress.objects.create(user=bob, email='other@example.com', verified=False, primary=False)
    confirm_url = reverse('account_confirm_email', args=[EmailConfirmationHMAC(bob_secondary).key])

    mocker.patch(
        'allauth.account.adapter.DefaultAccountAdapter.confirm_email',
        side_effect=IntegrityError('NOT NULL constraint failed: unrelated_table.col'),
    )
    client.force_login(bob)
    with pytest.raises(IntegrityError, match='unrelated_table'):
        client.post(confirm_url, secure=True)


def test_make_primary_handles_concurrent_integrity_error_cleanly(client, mocker):
    bob = _create_user('bob@example.com', verified=False)
    bob_secondary = EmailAddress.objects.create(user=bob, email='race@example.com', verified=False, primary=False)

    mocker.patch(
        'allauth.account.views.EmailView._action_primary',
        side_effect=IntegrityError('UNIQUE constraint failed: base_user.email'),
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


def test_make_primary_reraises_unrelated_integrity_error(client, mocker):
    bob = _create_user('bob@example.com', verified=False)
    EmailAddress.objects.create(user=bob, email='other@example.com', verified=False, primary=False)

    mocker.patch(
        'allauth.account.views.EmailView._action_primary',
        side_effect=IntegrityError('NOT NULL constraint failed: unrelated_table.col'),
    )
    client.force_login(bob)
    with pytest.raises(IntegrityError, match='unrelated_table'):
        client.post(
            reverse('eventyay_common:account.email'),
            {'email': 'other@example.com', 'action_primary': ''},
            secure=True,
        )


def test_acquire_email_claim_lock_uses_normalized_key_on_postgresql(mocker):
    cursor = mocker.MagicMock()
    cursor_cm = mocker.MagicMock()
    cursor_cm.__enter__.return_value = cursor
    mocker.patch.object(connection, 'vendor', 'postgresql')
    mocker.patch.object(connection, 'cursor', return_value=cursor_cm)

    with transaction.atomic():
        acquire_email_claim_lock('Alice@Example.com')
        acquire_email_claim_lock(' alice@example.com ')

    lock_calls = [
        call.args for call in cursor.execute.call_args_list if call.args[0] == 'SELECT pg_advisory_xact_lock(%s)'
    ]
    assert len(lock_calls) == 2
    assert lock_calls[0][1] == lock_calls[1][1]


def test_speaker_profile_form_rejects_other_accounts_verified_secondary_email(event):
    alice = _create_user('alice@example.com', verified=True)
    EmailAddress.objects.create(user=alice, email='alice-secondary@example.com', verified=True, primary=False)
    bob = _create_user('bob@example.com', verified=True)

    with scope(event=event, organizer=event.organizer):
        form = SpeakerProfileForm(
            data={'fullname': 'Bob', 'email': 'alice-secondary@example.com'},
            event=event,
            user=bob,
            with_email=True,
        )
        assert not form.is_valid()
        assert 'email' in form.errors


def test_talkimport_does_not_assign_claimed_secondary_email_to_other_user(event):
    alice = _create_user('alice@example.com', verified=True)
    EmailAddress.objects.create(user=alice, email='alice-secondary@example.com', verified=True, primary=False)
    no_email_speaker = User.objects.create_user(email=None, fullname='No Email Speaker', code='SPK123')

    with scope(event=event, organizer=event.organizer):
        matched = _upsert_session_speaker(event, 'SPK123', 'No Email Speaker')
        assert matched == no_email_speaker

        owner = _upsert_session_speaker(event, 'alice-secondary@example.com', 'Alice Secondary')
        assert owner == alice

    no_email_speaker.refresh_from_db()
    assert no_email_speaker.email is None

    with scope(event=event, organizer=event.organizer):
        legit = _upsert_session_speaker(event, 'legit-speaker@example.com', 'Legit Speaker')
        assert legit is not None
        assert legit.email == 'legit-speaker@example.com'


def test_organizer_request_review_reuses_owner_of_verified_secondary_email():
    alice = _create_user('alice@example.com', verified=True)
    EmailAddress.objects.create(user=alice, email='alice-secondary@example.com', verified=True, primary=False)
    reviewer = _create_user('admin@example.com', verified=True)
    application = OrganizerRequest.objects.create(
        name='Alice',
        email='alice-secondary@example.com',
        organizer_name='Alice Org',
        slug='alice-org',
    )

    reviewed = review_request(
        application.pk,
        reviewer,
        approve=True,
        organizer_name='Alice Org',
        slug='alice-org',
    )
    assert reviewed.user == alice
    assert reviewed.new_account is False


def test_import_submission_row_acquires_speaker_email_locks_in_sorted_order(event, mocker):
    with scope(event=event, organizer=event.organizer):
        SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
    locked_emails = []
    mocker.patch('eventyay.base.services.talkimport.acquire_email_claim_lock', side_effect=locked_emails.append)

    with scope(event=event, organizer=event.organizer):
        _import_submission_row(
            event,
            {'title': 'csv:title', 'linked_speakers': 'csv:linked_speakers', 'speakers': 'csv:speakers'},
            {
                'title': 'Lock Order Session',
                'linked_speakers': 'zoe@example.com, amy@example.com',
                'speakers': 'Zoe, Amy',
            },
            acting_user=None,
        )

    assert locked_emails[:2] == ['amy@example.com', 'zoe@example.com']


def test_signup_rechecks_claimed_email_in_save_user_and_shows_form_error(client, mocker):
    _alice = _create_user('alice@example.com', verified=False)
    mocker.patch('allauth.account.forms.SignupForm.clean_email', return_value='alice@example.com')

    response = client.post(
        reverse('account_signup'),
        {
            'email': 'alice@example.com',
            'password1': 'unique-password-999!',
            'password2': 'unique-password-999!',
        },
        secure=True,
    )

    assert response.status_code == 200
    assert 'A user is already registered with this email address.' in response.content.decode()
    assert User.objects.filter(email='alice@example.com').count() == 1


def test_action_primary_locks_user_before_email_claim_lock(client, mocker):
    bob = _create_user('bob@example.com', verified=False)
    EmailAddress.objects.create(user=bob, email='bob-alt@example.com', verified=True, primary=False)
    events = []
    orig_select_for_update = User.objects.select_for_update

    def track_select_for_update(*args, **kwargs):
        events.append('user_select_for_update')
        return orig_select_for_update(*args, **kwargs)

    mocker.patch.object(User.objects, 'select_for_update', side_effect=track_select_for_update)
    mocker.patch(
        'eventyay.eventyay_common.views.account.email.acquire_email_claim_lock',
        side_effect=lambda email: events.append(f'email_lock:{email}'),
    )

    client.force_login(bob)
    response = client.post(
        reverse('eventyay_common:account.email'),
        {'email': 'bob-alt@example.com', 'action_primary': ''},
        secure=True,
    )

    assert response.status_code == 302
    assert events == ['user_select_for_update', 'email_lock:bob-alt@example.com']


def test_orga_speaker_detail_handles_save_time_email_claimed_error(client, event, mocker):
    orga = User.objects.create_user(email='orga@example.com', password='test-password-123!', is_superuser=True)
    speaker = _create_user('speaker@example.com', verified=True)
    alice = _create_user('alice@example.com', verified=True)
    with scope(event=event, organizer=event.organizer):
        SpeakerProfile.objects.create(user=speaker, event=event, display_name='Speaker')

    save_time_checks = []

    def claim_email_at_save_time(email):
        save_time_checks.append(email)
        EmailAddress.objects.get_or_create(
            user=alice,
            email='alice-secondary@example.com',
            defaults={'verified': True, 'primary': False},
        )

    mocker.patch('eventyay.person.forms.profile.acquire_email_claim_lock', side_effect=claim_email_at_save_time)
    client.force_login(orga)
    url = reverse(
        'orga:speakers.edit',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'code': speaker.code},
    )
    response = client.post(
        url,
        {
            'fullname': 'Speaker',
            'email': 'alice-secondary@example.com',
            'biography': 'Speaker bio',
        },
        secure=True,
    )

    assert response.status_code == 200
    assert 'email' in response.context['form'].errors, response.context['form'].errors
    assert str(get_email_address_error()) in [str(err) for err in response.context['form'].errors['email']]
    assert save_time_checks == ['alice-secondary@example.com']
    speaker.refresh_from_db()
    assert speaker.email == 'speaker@example.com'


def test_orga_speaker_create_handles_save_time_email_claimed_error(client, event, mocker):
    orga = User.objects.create_user(email='orga2@example.com', password='test-password-123!', is_superuser=True)
    alice = _create_user('alice@example.com', verified=True)

    save_time_checks = []

    def claim_email_at_save_time(email):
        save_time_checks.append(email)
        EmailAddress.objects.get_or_create(
            user=alice,
            email='alice-secondary@example.com',
            defaults={'verified': True, 'primary': False},
        )

    mocker.patch('eventyay.person.forms.profile.acquire_email_claim_lock', side_effect=claim_email_at_save_time)
    client.force_login(orga)
    url = reverse(
        'orga:speakers.create',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug},
    )
    response = client.post(
        url,
        {
            'fullname': 'New Speaker',
            'email': 'alice-secondary@example.com',
            'biography': 'Speaker bio',
        },
        secure=True,
    )

    assert response.status_code == 200
    assert 'email' in response.context['form'].errors, response.context['form'].errors
    assert str(get_email_address_error()) in [str(err) for err in response.context['form'].errors['email']]
    assert save_time_checks == ['alice-secondary@example.com']
    assert not User.objects.filter(email='alice-secondary@example.com').exists()


def test_orga_user_settings_rejects_other_accounts_verified_secondary_email(client):
    alice = _create_user('alice@example.com', verified=True)
    EmailAddress.objects.create(user=alice, email='alice-secondary@example.com', verified=True, primary=False)
    orga = _create_user('orga@example.com', verified=True)

    client.force_login(orga)
    response = client.post(
        reverse('orga:user.view'),
        {
            'form': 'login',
            'old_password': 'test-password-123!',
            'email': 'alice-secondary@example.com',
        },
        secure=True,
    )

    assert response.status_code == 200
    assert response.context['login_form'].errors['email']
    orga.refresh_from_db()
    assert orga.email == 'orga@example.com'


def test_orga_user_settings_handles_save_time_email_claimed_error(client, mocker):
    alice = _create_user('alice@example.com', verified=True)
    orga = _create_user('orga@example.com', verified=True)

    save_time_checks = []

    def claim_email_at_save_time(email):
        save_time_checks.append(email)
        EmailAddress.objects.get_or_create(
            user=alice,
            email='alice-secondary@example.com',
            defaults={'verified': True, 'primary': False},
        )

    mocker.patch('eventyay.person.forms.auth.acquire_email_claim_lock', side_effect=claim_email_at_save_time)
    client.force_login(orga)
    response = client.post(
        reverse('orga:user.view'),
        {
            'form': 'login',
            'old_password': 'test-password-123!',
            'email': 'alice-secondary@example.com',
        },
        secure=True,
    )

    assert response.status_code == 200
    assert save_time_checks == ['alice-secondary@example.com']
    assert str(EMAIL_ADDRESS_ERROR) in [str(err) for err in response.context['login_form'].errors['email']]
    orga.refresh_from_db()
    assert orga.email == 'orga@example.com'


@pytest.mark.django_db(transaction=True, available_apps=[app.name for app in apps.get_app_configs()])
@pytest.mark.skipif(connection.vendor != 'postgresql', reason='Requires PostgreSQL row and advisory locks.')
def test_organizer_approval_and_make_primary_complete_without_deadlock_on_postgresql(mocker):
    mocker.patch('eventyay.base.models.cache.VersionedModel._set_cache_version_sync')
    alice = _create_user('alice@example.com', verified=True)
    EmailAddress.objects.create(user=alice, email='alice-secondary@example.com', verified=True, primary=False)
    reviewer = _create_user('admin@example.com', verified=True)
    application = OrganizerRequest.objects.create(
        name='Alice',
        email='alice-secondary@example.com',
        organizer_name='Alice Org',
        slug='alice-org',
    )

    review_holding_locks = threading.Event()
    make_primary_entering = threading.Event()
    events = []
    events_lock = threading.Lock()
    orig_acquire_lock = acquire_email_claim_lock
    orig_action_primary = EmailAddressManagementView._action_primary

    def coordinated_review_lock(email):
        orig_acquire_lock(email)
        with events_lock:
            events.append('review_holding_locks')
        review_holding_locks.set()
        assert make_primary_entering.wait(timeout=10)
        with events_lock:
            events.append('review_releasing')

    def coordinated_action_primary(self, request, *args, **kwargs):
        assert review_holding_locks.wait(timeout=10)
        with events_lock:
            events.append('make_primary_entering')
        make_primary_entering.set()
        result = orig_action_primary(self, request, *args, **kwargs)
        with events_lock:
            events.append('make_primary_completed')
        return result

    def coordinated_make_primary_lock(email):
        orig_acquire_lock(email)
        with events_lock:
            events.append('make_primary_acquired_lock')

    mocker.patch(
        'eventyay.base.services.organizer_requests.acquire_email_claim_lock',
        side_effect=coordinated_review_lock,
    )
    mocker.patch(
        'eventyay.eventyay_common.views.account.email.acquire_email_claim_lock',
        side_effect=coordinated_make_primary_lock,
    )
    mocker.patch.object(EmailAddressManagementView, '_action_primary', coordinated_action_primary)

    def run_review():
        try:
            return review_request(
                application.pk,
                reviewer,
                approve=True,
                organizer_name='Alice Org',
                slug='alice-org',
            )
        finally:
            connections.close_all()

    other_client = Client()
    other_client.force_login(alice)

    def run_make_primary():
        try:
            return other_client.post(
                reverse('eventyay_common:account.email'),
                {'email': 'alice-secondary@example.com', 'action_primary': ''},
                secure=True,
            )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        review_future = executor.submit(run_review)
        primary_future = executor.submit(run_make_primary)
        reviewed = review_future.result(timeout=15)
        response = primary_future.result(timeout=15)

    assert response.status_code == 302
    assert events == [
        'review_holding_locks',
        'make_primary_entering',
        'review_releasing',
        'make_primary_acquired_lock',
        'make_primary_completed',
    ]
    alice.refresh_from_db()
    assert alice.email == 'alice-secondary@example.com'
    assert EmailAddress.objects.get(user=alice, email='alice-secondary@example.com').primary is True
    assert EmailAddress.objects.get(user=alice, email='alice@example.com').primary is False
    assert reviewed.status == OrganizerRequest.Status.APPROVED
    assert reviewed.user_id == alice.pk
    assert reviewed.new_account is False
    assert alice.default_organizer_id == reviewed.organizer_id


@pytest.mark.django_db(transaction=True, available_apps=[app.name for app in apps.get_app_configs()])
@pytest.mark.skipif(connection.vendor != 'postgresql', reason='Requires PostgreSQL row locks.')
def test_review_request_handles_nowait_lock_contention_without_creating_duplicate_user(mocker):
    mocker.patch('eventyay.base.models.cache.VersionedModel._set_cache_version_sync')
    alice = _create_user('alice@example.com', verified=True)
    reviewer = _create_user('admin@example.com', verified=True)
    application = OrganizerRequest.objects.create(
        name='Alice',
        email='alice@example.com',
        organizer_name='Alice Org',
        slug='alice-org-locked',
    )

    mocker.patch(
        'eventyay.base.services.organizer_requests.find_email_claim_owner',
        side_effect=[None, alice],
    )

    row_locked = threading.Event()
    release_lock = threading.Event()

    def hold_alice_row_lock():
        try:
            with transaction.atomic():
                User.objects.select_for_update().only('pk').get(pk=alice.pk)
                row_locked.set()
                assert release_lock.wait(timeout=10)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        lock_future = executor.submit(hold_alice_row_lock)
        assert row_locked.wait(timeout=10)
        try:
            with pytest.raises(ValidationError) as exc_info:
                review_request(
                    application.pk,
                    reviewer,
                    approve=True,
                    organizer_name='Alice Org',
                    slug='alice-org-locked',
                )
        finally:
            release_lock.set()
        lock_future.result(timeout=10)

    assert exc_info.value.code == 'user_locked'
    application.refresh_from_db()
    assert application.status == OrganizerRequest.Status.PENDING
    assert User.objects.filter(email='alice@example.com').count() == 1


@pytest.mark.django_db(transaction=True, available_apps=[app.name for app in apps.get_app_configs()])
@pytest.mark.skipif(connection.vendor != 'postgresql', reason='Requires PostgreSQL row locks.')
def test_talkimport_speaker_handlers_return_controlled_error_on_nowait_lock_contention(event, mocker):
    mocker.patch('eventyay.base.models.cache.VersionedModel._set_cache_version_sync')
    alice = _create_user('alice@example.com', verified=True)
    EmailAddress.objects.create(user=alice, email='alice-secondary@example.com', verified=True, primary=False)
    importer = _create_user('importer@example.com', verified=True)
    mocker.patch(
        'eventyay.base.services.talkimport.find_email_claim_owner',
        side_effect=[None, alice, None, None, alice],
    )

    speaker_cf = CachedFile.objects.create(
        filename='speakers.csv',
        type='text/csv',
        file=SimpleUploadedFile(
            'speakers.csv',
            b'email,name,biography\nalice-secondary@example.com,Alice,Speaker bio\n',
            content_type='text/csv',
        ),
    )
    with scope(event=event, organizer=event.organizer):
        SubmissionType.objects.create(event=event, name='Talk', default_duration=30)
    session_cf = CachedFile.objects.create(
        filename='sessions.csv',
        type='text/csv',
        file=SimpleUploadedFile(
            'sessions.csv',
            b'title,linked_speakers,speakers\nLocked Session,alice-secondary@example.com,Alice\n',
            content_type='text/csv',
        ),
    )

    row_locked = threading.Event()
    release_lock = threading.Event()

    def hold_alice_row_lock():
        try:
            with transaction.atomic():
                User.objects.select_for_update().only('pk').get(pk=alice.pk)
                row_locked.set()
                assert release_lock.wait(timeout=10)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as executor:
        lock_future = executor.submit(hold_alice_row_lock)
        assert row_locked.wait(timeout=10)
        try:
            speaker_result = import_speakers.apply(
                args=(
                    event.pk,
                    str(speaker_cf.id),
                    {'email': 'csv:email', 'full_name': 'csv:name', 'biography': 'csv:biography'},
                    'en',
                    importer.pk,
                )
            ).get()
            session_result = import_submissions.apply(
                args=(
                    event.pk,
                    str(session_cf.id),
                    {'title': 'csv:title', 'linked_speakers': 'csv:linked_speakers', 'speakers': 'csv:speakers'},
                    'en',
                    importer.pk,
                )
            ).get()
        finally:
            release_lock.set()
        lock_future.result(timeout=10)

    assert speaker_result['created'] == 0
    assert speaker_result['updated'] == 0
    assert speaker_result['skipped'] == 1
    assert len(speaker_result['errors']) == 1
    assert 'currently being updated' in speaker_result['errors'][0]

    assert session_result['created'] == 0
    assert session_result['updated'] == 0
    assert session_result['skipped'] == 1
    assert len(session_result['errors']) == 1
    assert 'currently being updated' in session_result['errors'][0]


@pytest.mark.django_db(transaction=True, available_apps=[app.name for app in apps.get_app_configs()])
@pytest.mark.skipif(connection.vendor != 'postgresql', reason='Requires PostgreSQL row locks.')
def test_import_submission_row_late_owner_after_prescan_avoids_deadlock_on_postgresql(event, mocker):
    mocker.patch('eventyay.base.models.cache.VersionedModel._set_cache_version_sync')
    with scope(event=event, organizer=event.organizer):
        SubmissionType.objects.create(event=event, name='Talk', default_duration=30)

    before_claim_lock = threading.Event()
    owner_locked = threading.Event()
    claim_acquired = threading.Event()
    orig_acquire_lock = acquire_email_claim_lock

    def coordinated_acquire_lock(email):
        if not before_claim_lock.is_set():
            before_claim_lock.set()
            assert owner_locked.wait(timeout=10)
        orig_acquire_lock(email)
        claim_acquired.set()

    mocker.patch(
        'eventyay.base.services.talkimport.acquire_email_claim_lock',
        side_effect=coordinated_acquire_lock,
    )

    def concurrent_signup_and_email_change():
        try:
            assert before_claim_lock.wait(timeout=10)
            late_owner = _create_user('late-owner@example.com', verified=True)
            with transaction.atomic():
                User.objects.select_for_update().only('pk').get(pk=late_owner.pk)
                owner_locked.set()
                assert claim_acquired.wait(timeout=10)
                orig_acquire_lock('late-owner@example.com')
            return late_owner.pk
        finally:
            connections.close_all()

    def run_import():
        try:
            with scope(event=event, organizer=event.organizer):
                return _import_submission_row(
                    event,
                    {'title': 'csv:title', 'linked_speakers': 'csv:linked_speakers', 'speakers': 'csv:speakers'},
                    {
                        'title': 'Late Owner Session',
                        'linked_speakers': 'late-owner@example.com',
                        'speakers': 'Late Owner',
                    },
                    acting_user=None,
                )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        signup_future = executor.submit(concurrent_signup_and_email_change)
        import_future = executor.submit(run_import)
        with pytest.raises(ImportExecutionError) as exc_info:
            import_future.result(timeout=15)
        late_owner_id = signup_future.result(timeout=15)

    assert 'currently being updated' in str(exc_info.value)
    assert User.objects.filter(email='late-owner@example.com').count() == 1
    assert User.objects.filter(pk=late_owner_id).exists()


@pytest.mark.django_db(transaction=True, available_apps=[app.name for app in apps.get_app_configs()])
@pytest.mark.skipif(connection.vendor != 'postgresql', reason='Requires PostgreSQL row locks.')
def test_import_speaker_row_refreshes_locked_user_before_email_write(event, mocker):
    mocker.patch('eventyay.base.models.cache.VersionedModel._set_cache_version_sync')
    speaker = User.objects.create_user(
        email=None,
        password='test-password-123!',
        fullname='Stale Speaker',
        code='SPK-STALE',
    )
    importer = _create_user('importer@example.com', verified=True)

    before_lock = threading.Event()
    concurrent_updated = threading.Event()
    orig_is_empty = talkimport_service.is_empty_rich_text

    def pause_before_lock(value):
        if not before_lock.is_set():
            before_lock.set()
            assert concurrent_updated.wait(timeout=10)
        return orig_is_empty(value)

    mocker.patch(
        'eventyay.base.services.talkimport.is_empty_rich_text',
        side_effect=pause_before_lock,
    )

    def concurrent_email_update():
        try:
            assert before_lock.wait(timeout=10)
            with transaction.atomic():
                User.objects.filter(pk=speaker.pk).update(email='concurrent@example.com')
            concurrent_updated.set()
        finally:
            connections.close_all()

    def run_import():
        try:
            with scope(event=event, organizer=event.organizer):
                return _import_speaker_row(
                    event,
                    {
                        'email': 'csv:email',
                        'full_name': 'csv:name',
                        'biography': 'csv:biography',
                        'identifier': 'csv:identifier',
                    },
                    {
                        'email': 'import@example.com',
                        'name': 'Stale Speaker',
                        'biography': 'Speaker bio',
                        'identifier': 'SPK-STALE',
                    },
                    importer,
                )
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=2) as executor:
        update_future = executor.submit(concurrent_email_update)
        import_future = executor.submit(run_import)
        import_future.result(timeout=15)
        update_future.result(timeout=15)

    speaker.refresh_from_db()
    assert speaker.email == 'concurrent@example.com'


def test_login_info_form_save_reloads_locked_user_and_preserves_concurrent_changes():
    user = _create_user('orga@example.com', verified=True)
    user.fullname = 'Initial Name'
    user.locale = 'en'
    user.save(update_fields=['fullname', 'locale'])

    stale_user = User.objects.get(pk=user.pk)
    form = LoginInfoForm(
        user=stale_user,
        data={
            'old_password': 'test-password-123!',
            'email': 'orga-updated@example.com',
            'password': 'new-password-456!',
            'password_repeat': 'new-password-456!',
        },
    )
    assert form.is_valid(), form.errors

    User.objects.filter(pk=user.pk).update(fullname='Concurrent Name', locale='de')
    form.save()

    user.refresh_from_db()
    assert user.email == 'orga-updated@example.com'
    assert user.check_password('new-password-456!')
    assert user.fullname == 'Concurrent Name'
    assert user.locale == 'de'


def test_login_info_form_password_only_save_preserves_concurrent_primary_email():
    user = _create_user('orga@example.com', verified=True)
    user.fullname = 'Initial Name'
    user.save(update_fields=['fullname'])

    stale_user = User.objects.get(pk=user.pk)
    form = LoginInfoForm(
        user=stale_user,
        data={
            'old_password': 'test-password-123!',
            'email': 'orga@example.com',
            'password': 'new-password-456!',
            'password_repeat': 'new-password-456!',
        },
    )
    assert form.is_valid(), form.errors

    User.objects.filter(pk=user.pk).update(email='orga-primary@example.com', fullname='Concurrent Name')
    form.save()

    user.refresh_from_db()
    assert user.email == 'orga-primary@example.com'
    assert user.fullname == 'Concurrent Name'
    assert user.check_password('new-password-456!')


@override_settings(CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}})
def test_user_change_password_does_not_overwrite_unrelated_concurrent_fields(
    mocker, django_capture_on_commit_callbacks
):
    user = _create_user('orga@example.com', verified=True)
    user.fullname = 'Initial Name'
    user.pw_reset_token = 'stale-token'
    user.save(update_fields=['fullname', 'pw_reset_token'])
    stale_user = User.objects.get(pk=user.pk)

    concurrent_user = User.objects.get(pk=user.pk)
    concurrent_user.email = 'orga-concurrent@example.com'
    concurrent_user.fullname = 'Concurrent Name'
    concurrent_user.save(update_fields=['email', 'fullname'])

    mocker.patch('eventyay.base.models.cache.sredis')
    with django_capture_on_commit_callbacks(execute=True):
        stale_user.change_password('new-password-789!')

    user.refresh_from_db()
    assert user.email == 'orga-concurrent@example.com'
    assert user.fullname == 'Concurrent Name'
    assert user.check_password('new-password-789!')
    assert user.pw_reset_token is None
    assert user.pw_reset_time is None

    assert stale_user.email == 'orga-concurrent@example.com'
    assert stale_user.fullname == 'Concurrent Name'
    assert stale_user.version == user.version

    cache = caches['process'] if 'process' in caches.settings else caches['default']
    cached_user = cache.get(stale_user._cachekey)
    assert cached_user is not None
    assert cached_user.email == 'orga-concurrent@example.com'
    assert cached_user.fullname == 'Concurrent Name'
    assert cached_user.version == user.version
