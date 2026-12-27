import time
from urllib.parse import urlsplit

import pytest
from allauth.account.internal.flows.email_verification_by_code import EMAIL_VERIFICATION_CODE_SESSION_KEY
from allauth.account.internal.stagekit import LOGIN_SESSION_KEY
from allauth.account.models import EmailAddress, EmailConfirmationHMAC
from bs4 import BeautifulSoup
from django.contrib import messages
from django.contrib.auth import SESSION_KEY, authenticate
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.test import Client, override_settings
from django.urls import reverse
from django_scopes import scope
from psycopg.errors import UniqueViolation
from rest_framework.exceptions import ValidationError as APIValidationError

from eventyay.api.serializers.speaker import SpeakerUpdateSerializer
from eventyay.base.forms.auth import RegistrationForm
from eventyay.base.models import NotificationSetting, SpeakerProfile, Submission, TeamInvite, User
from eventyay.base.models.auth import EmailOwnershipConflict, StaffSession
from eventyay.base.models.auth_token import UserApiToken
from eventyay.cfp.flow import UserStep
from eventyay.common.consts import KEY_SIGNUP_KEEP_LOGGED_IN
from eventyay.control.forms.users import UserEditForm
from eventyay.eventyay_common.forms.email import AccountSignupForm, AddAccountEmailForm
from eventyay.eventyay_common.services.email import EMAIL_UNAVAILABLE, is_email_conflict_error
from eventyay.orga.forms.submission import AddSpeakerForm
from eventyay.person.forms.auth import LoginInfoForm
from eventyay.person.forms.profile import SpeakerProfileForm
from eventyay.person.forms.user import UserForm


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


def assert_unavailable(response):
    assert response.status_code == 302
    assert any(
        message.level == messages.ERROR and str(message) == str(EMAIL_UNAVAILABLE)
        for message in messages.get_messages(response.wsgi_request)
    )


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


def test_verified_secondary_cannot_be_added_or_promoted_by_another_account(client, user, email_url, mailoutbox):
    owner = User.objects.create_user(email='owner@example.com')
    email = 'secondary@example.com'
    EmailAddress.objects.create(user=owner, email=email, verified=True)
    # Without a verified address, allauth normally allows promotion before confirmation.
    user.emailaddress_set.update(verified=False)

    response = client.post(email_url, {'email': email.upper(), 'action_add': ''}, secure=True)
    assert response.status_code == 200
    assert response.context_data['form'].has_error('email', 'email_taken')
    assert not user.emailaddress_set.filter(email=email).exists()
    assert not mailoutbox

    pending = EmailAddress.objects.create(user=user, email=email)
    assert_unavailable(client.post(email_url, {'email': email, 'action_primary': ''}, secure=True))
    pending.refresh_from_db()
    assert not pending.primary
    assert User.objects.get(pk=user.pk).email == user.email


@pytest.mark.parametrize('claim', ['primary', 'verified_secondary'])
@pytest.mark.parametrize('mode', ['default', 'code', 'change'])
def test_add_rechecks_an_address_claimed_after_validation(
    client, user, email_url, mailoutbox, mocker, settings, claim, mode
):
    settings.ACCOUNT_EMAIL_VERIFICATION_BY_CODE_ENABLED = mode == 'code'
    settings.ACCOUNT_CHANGE_EMAIL = mode == 'change'
    email = 'late-claim@example.com'
    owner = User.objects.create_user(email='owner@example.com')
    clean_email = AddAccountEmailForm.clean_email

    def claim_after_validation(form):
        result = clean_email(form)
        if claim == 'primary':
            owner.email = result
            owner.save(update_fields=['email'])
        else:
            EmailAddress.objects.create(user=owner, email=result, verified=True)
        return result

    mocker.patch.object(AddAccountEmailForm, 'clean_email', claim_after_validation)
    response = client.post(email_url, {'email': email, 'action_add': ''}, secure=True)

    assert response.status_code == 200
    assert response.context_data['form'].has_error('email', 'email_taken')
    assert not EmailAddress.objects.filter(user=user, email=email).exists()
    assert not mailoutbox
    if claim == 'primary':
        assert User.objects.get(pk=owner.pk).email == email
    else:
        assert EmailAddress.objects.get(email=email, verified=True).user_id == owner.pk


@pytest.mark.parametrize('verified', [False, True])
def test_conflicting_address_cannot_resend_or_offer_confirmation(client, user, email_url, mailoutbox, verified):
    owner = User.objects.create_user(email='claimed@example.com')
    EmailAddress.objects.create(user=owner, email=owner.email, primary=True, verified=verified)
    pending = EmailAddress.objects.create(user=user, email=owner.email)

    assert_unavailable(client.post(email_url, {'email': pending.email, 'action_send': ''}, secure=True))
    assert not mailoutbox
    link = confirmation_url(pending)
    response = client.get(link, secure=True)
    assert response.status_code == 200
    assert f'action="{link}"' not in response.content.decode()
    expected = 'already confirmed by a different account' if verified else str(EMAIL_UNAVAILABLE)
    assert expected in response.content.decode()

    # Conflicting entries must remain removable.
    assert client.post(email_url, {'email': pending.email, 'action_remove': ''}, secure=True).status_code == 302
    assert not EmailAddress.objects.filter(pk=pending.pk).exists()


def test_confirmation_rechecks_the_account_on_the_link(client, user, email_url, mailoutbox):
    email = 'pending@example.com'
    pending = EmailAddress.objects.create(user=user, email=email)
    link = confirmation_url(pending)
    owner = User.objects.create_user(email=pending.email)
    primary = EmailAddress.objects.create(user=owner, email=owner.email, primary=True)

    # The mailbox owner opens the other account's outstanding link while logged in.
    client.force_login(owner)
    response = client.post(link, secure=True)

    assert_unavailable(response)
    pending.refresh_from_db()
    assert not pending.verified
    assert client.post(email_url, {'email': email, 'action_send': ''}, secure=True).status_code == 302
    assert [mail.to for mail in mailoutbox] == [[email]]
    assert client.post(confirmation_url(primary), secure=True).status_code == 302
    primary.refresh_from_db()
    assert primary.verified


def mailed_confirmation_url(message):
    prefix = reverse('account_email_verification_sent')
    links = [urlsplit(word).path for word in message.body.split() if word.startswith('https://')]
    (link,) = [path for path in links if path.startswith(prefix)]
    return link


@pytest.mark.parametrize(
    'password', ['testpass123', 'different-password-776!'], ids=['same-password', 'different-password']
)
# Allauth's three-minute cooldown is shared per address across accounts and tests
# using the same cache. This test needs both verification links immediately.
@override_settings(ACCOUNT_EMAIL_CONFIRMATION_COOLDOWN=0)
def test_signup_claims_another_accounts_pending_secondary(client, user, email_url, mailoutbox, password):
    email = 'pending@example.com'
    assert client.post(email_url, {'email': email, 'action_add': ''}, secure=True).status_code == 302
    old_link = mailed_confirmation_url(mailoutbox.pop())

    # A second browser signs up and returns to the regular login without confirming.
    other = Client()
    signup = other.post(
        reverse('account_signup'),
        {'email': email.upper(), 'password1': password, 'password2': password},
        secure=True,
    )
    assert signup.url == reverse('account_email_verification_sent')
    assert SESSION_KEY not in other.session
    owner = User.objects.get(email=email)
    assert owner.pk != user.pk
    primary = owner.emailaddress_set.get(email=email, primary=True)
    assert not primary.verified
    new_link = mailed_confirmation_url(mailoutbox.pop())

    login = other.post(reverse('auth.login'), {'email': email, 'password': password}, secure=True)
    assert login.status_code == 302
    assert int(other.session[SESSION_KEY]) == owner.pk
    assert int(client.session[SESSION_KEY]) == user.pk

    page = client.get(old_link, secure=True)
    assert page.status_code == 200
    assert str(EMAIL_UNAVAILABLE) in page.content.decode()
    assert not BeautifulSoup(page.content, 'html.parser').find('form', action=old_link)
    assert_unavailable(client.post(old_link, secure=True))
    assert_unavailable(client.post(email_url, {'email': email, 'action_send': ''}, secure=True))
    assert not mailoutbox
    assert user.emailaddress_set.filter(email=email, primary=False, verified=False).exists()

    assert other.post(new_link, secure=True).status_code == 302
    primary.refresh_from_db()
    assert primary.verified


@pytest.mark.parametrize('claimed', [False, True])
def test_pending_secondary_is_not_a_login_address(user, claimed):
    email = 'pending@example.com'
    EmailAddress.objects.create(user=user, email=email)
    if claimed:
        User.objects.create_user(email=email, password='different-password-776!')
    assert authenticate(email=email, password='testpass123') is None
    assert authenticate(username=email.upper(), password='testpass123') is None


def test_legacy_mixed_case_primary_takes_precedence(user):
    email = 'Owner@Example.com'
    User.objects.filter(pk=user.pk).update(email=email)
    other_password = 'different-password-776!'
    other = User.objects.create_user(email='other@example.com', password=other_password)
    EmailAddress.objects.create(user=other, email=email.lower(), verified=True)

    assert authenticate(email=email.lower(), password='testpass123') == user
    assert authenticate(email=email.lower(), password=other_password) is None


def test_verified_secondary_remains_a_login_address(user):
    EmailAddress.objects.create(user=user, email='Secondary@Example.com', verified=True)
    assert authenticate(email='secondary@example.com', password='testpass123') == user


@pytest.mark.parametrize('primary', [True, False], ids=['unverified-primary', 'verified-secondary'])
@override_settings(SITE_URL='https://testserver', SITE_NETLOC='testserver')
def test_signup_preserves_existing_account_response(client, user, mocker, primary):
    email = user.email if primary else 'verified-secondary@example.com'
    EmailAddress.objects.create(user=user, email=email, primary=primary, verified=not primary)
    notify = mocker.patch('eventyay.eventyay_common.adapter.CustomAccountAdapter.send_account_already_exists_mail')
    password = 'different-password-776!'
    response = client.post(
        reverse('account_signup'),
        {'email': email.upper(), 'password1': password, 'password2': password},
        secure=True,
    )
    assert response.url == reverse('account_email_verification_sent')
    notify.assert_called_once_with(email)
    assert SESSION_KEY not in client.session
    assert not User.objects.filter(email=email).exclude(pk=user.pk).exists()
    user.refresh_from_db()
    assert user.check_password('testpass123')


def test_confirmation_rolls_back_a_late_verified_email_conflict(client, user, email_url, mocker):
    owner = User.objects.create_user(email='other@example.com')
    email = 'verified@example.com'
    EmailAddress.objects.create(user=owner, email=email, verified=True)
    pending = EmailAddress.objects.create(user=user, email=email)
    # Simulate a claim that neither precheck saw and let PostgreSQL enforce unique_verified_email.
    mocker.patch('eventyay.eventyay_common.adapter.is_email_claimed_elsewhere', return_value=False)
    mocker.patch.object(EmailAddress, 'can_set_verified', return_value=True)

    assert_unavailable(client.post(confirmation_url(pending), secure=True))

    pending.refresh_from_db()
    assert not pending.verified
    assert not pending.primary
    assert EmailAddress.objects.get(email=email, verified=True).user_id == owner.pk


def request_email_code(client, email_url, mailoutbox, email):
    response = client.post(email_url, {'email': email, 'action_add': ''}, secure=True)
    assert response.status_code == 302
    assert response.url == reverse('account_email_verification_sent')
    assert not EmailAddress.objects.filter(email=email).exists()
    code = client.session[EMAIL_VERIFICATION_CODE_SESSION_KEY]['code']
    assert [mail.to for mail in mailoutbox] == [[email]]
    assert code in mailoutbox[0].body
    return response.url, code


@override_settings(ACCOUNT_EMAIL_VERIFICATION_BY_CODE_ENABLED=True)
def test_code_verification_confirms_new_address(client, user, email_url, mailoutbox):
    email = 'code-available@example.com'
    url, code = request_email_code(client, email_url, mailoutbox, email)
    page = client.get(url, secure=True)
    assert page.status_code == 200
    soup = BeautifulSoup(page.content, 'html.parser')
    assert soup.find('input', attrs={'name': 'code'}) is not None
    assert soup.find('a', href=reverse('account_email')).get_text(strip=True) == 'Cancel'
    assert soup.find('form', action=reverse('account_logout')) is None

    invalid = client.post(url, {'code': 'wrong-code'}, secure=True)
    assert invalid.status_code == 200
    form = invalid.context_data['verify_form']
    assert form.has_error('code', 'incorrect_code')
    assert form.errors['code'][0] in invalid.content.decode()
    assert not EmailAddress.objects.filter(email=email).exists()

    assert client.post(url, {'code': code}, secure=True).status_code == 302
    address = EmailAddress.objects.get(user=user, email=email)
    assert address.verified
    assert not address.primary


@pytest.mark.parametrize('flow', ['signup', 'login'])
@override_settings(
    SITE_URL='https://testserver',
    SITE_NETLOC='testserver',
    ACCOUNT_EMAIL_VERIFICATION_BY_CODE_ENABLED=True,
    EVENTYAY_LONG_SESSIONS=True,
)
def test_cancel_code_verification_ends_pending_stage(client, flow):
    email = f'pending-{flow}@example.com'
    password = 'unique-password-776!'
    if flow == 'login':
        user = User.objects.create_user(email=email, password=password)
        EmailAddress.objects.create(user=user, email=email, primary=True)
        response = client.post(reverse('account_login'), {'login': email, 'password': password}, secure=True)
    else:
        response = client.post(
            reverse('account_signup'),
            {'email': email, 'password1': password, 'password2': password, 'keep_logged_in': 'on'},
            secure=True,
        )
        assert client.session[KEY_SIGNUP_KEEP_LOGGED_IN]
    assert response.status_code == 302
    assert response.url == reverse('account_email_verification_sent')
    assert LOGIN_SESSION_KEY in client.session
    assert EMAIL_VERIFICATION_CODE_SESSION_KEY in client.session

    page = client.get(response.url, secure=True)
    soup = BeautifulSoup(page.content, 'html.parser')
    form = soup.find('form', action=reverse('account_logout'))
    assert form is not None and form['method'] == 'post'
    assert form.find_parent('form') is None
    button = soup.find('button', attrs={'form': form['id']})
    assert button.get_text(strip=True) == 'Cancel'
    data = {field['name']: field['value'] for field in form.find_all('input')}

    # Submit the actual cancel form without entering a code.
    browser = Client(enforce_csrf_checks=True, HTTP_ORIGIN='https://testserver')
    browser.cookies.update(client.cookies)
    assert browser.post(form['action'], secure=True).status_code == 403
    assert LOGIN_SESSION_KEY in browser.session
    cancelled = browser.post(form['action'], data, secure=True)
    assert cancelled.status_code == 302
    assert cancelled.url == reverse('auth.login')
    assert LOGIN_SESSION_KEY not in browser.session
    assert EMAIL_VERIFICATION_CODE_SESSION_KEY not in browser.session
    assert KEY_SIGNUP_KEEP_LOGGED_IN not in browser.session
    assert browser.get(cancelled.url, secure=True).status_code == 200

    # A different user signing in on this browser must not resume the previous prompt.
    browser.force_login(User.objects.create_user(email='another@example.com'))
    assert browser.get(response.url, secure=True).url == reverse('account_email')


@override_settings(SITE_URL='https://testserver', SITE_NETLOC='testserver')
def test_logout_clears_signup_preference_without_verification_code(client):
    # Link verification and expired codes can leave only the signup preference behind.
    session = client.session
    session[KEY_SIGNUP_KEEP_LOGGED_IN] = True
    session.save()

    response = client.post(reverse('account_logout'), {'next': reverse('auth.login')}, secure=True)

    assert response.status_code == 302
    assert KEY_SIGNUP_KEEP_LOGGED_IN not in client.session


@pytest.mark.parametrize('conflict', ['precheck', 'verified_secondary', 'primary'])
@override_settings(ACCOUNT_EMAIL_VERIFICATION_BY_CODE_ENABLED=True)
def test_code_verification_rejects_late_conflict(client, user, email_url, mailoutbox, mocker, settings, conflict):
    settings.ACCOUNT_CHANGE_EMAIL = conflict == 'primary'
    email = f'code-{conflict}@example.com'
    old_email = user.email
    url, code = request_email_code(client, email_url, mailoutbox, email)

    # The other account claims the address after allauth validates the code.
    owner = User.objects.create_user(email='other@example.com' if conflict == 'verified_secondary' else email)
    mocker.patch('allauth.account.forms.email_already_exists', return_value=(email, False))
    if conflict != 'precheck':
        # Exercise PostgreSQL's uniqueness checks, including rollback after inserting a new primary.
        mocker.patch('eventyay.eventyay_common.adapter.is_email_claimed_elsewhere', return_value=False)
    if conflict == 'verified_secondary':
        EmailAddress.objects.create(user=owner, email=email, verified=True)
        mocker.patch.object(EmailAddress, 'can_set_verified', return_value=True)

    assert_unavailable(client.post(url, {'code': code}, secure=True))
    assert not EmailAddress.objects.filter(user=user, email=email).exists()
    user.refresh_from_db()
    assert user.email == user.emailaddress_set.get(primary=True).email == old_email
    if conflict == 'verified_secondary':
        assert EmailAddress.objects.get(email=email, verified=True).user_id == owner.pk
    else:
        assert User.objects.get(pk=owner.pk).email == email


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
        mocker.patch('eventyay.eventyay_common.views.account.email.is_email_claimed_elsewhere', return_value=False)

    response = client.post(email_url, {'email': owner.email, 'action_primary': ''}, secure=True)

    assert_unavailable(response)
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


@override_settings(SITE_URL='https://testserver', SITE_NETLOC='testserver')
def test_signup_rechecks_an_address_claimed_after_validation(client, user, mocker):
    email = 'late-claim@example.com'
    validate_email = AccountSignupForm.validate_unique_email

    def claim_after_validation(form, value):
        result = validate_email(form, value)
        EmailAddress.objects.create(user=user, email=value, verified=True)
        return result

    mocker.patch.object(AccountSignupForm, 'validate_unique_email', claim_after_validation)
    notify = mocker.patch('eventyay.eventyay_common.adapter.CustomAccountAdapter.send_account_already_exists_mail')
    response = client.post(
        reverse('account_signup'),
        {'email': email, 'password1': 'unique-password-776!', 'password2': 'unique-password-776!'},
        secure=True,
    )

    assert response.status_code == 302
    assert response.url == reverse('account_email_verification_sent')
    assert not User.objects.filter(email=email).exists()
    notify.assert_called_once_with(email)


@pytest.fixture
def login_data(user):
    return {
        'form': 'login',
        'old_password': 'testpass123',
        'password': 'New-Password-123!',
        'password_repeat': 'New-Password-123!',
        'email': user.email,
    }


@pytest.mark.parametrize('late_claim', [False, True])
@override_settings(SITE_URL='https://testserver', SITE_NETLOC='testserver')
def test_organizer_login_rejects_another_accounts_verified_email(
    authenticated_client, user, login_data, mocker, late_claim
):
    owner = User.objects.create_user(email='owner@example.com')
    email = 'verified-secondary@example.com'
    EmailAddress.objects.create(user=owner, email=email, verified=True)
    if late_claim:
        mocker.patch('eventyay.person.forms.auth.is_email_claimed_elsewhere', side_effect=[False, True])

    login_data['email'] = email.upper()
    response = authenticated_client.post(reverse('orga:user.view'), login_data, secure=True)

    assert response.status_code == 200
    assert response.context['login_form'].has_error('email', 'email_taken')
    saved_user = User.objects.get(pk=user.pk)
    assert saved_user.email == user.email
    assert saved_user.password == user.password


@override_settings(SITE_URL='https://testserver', SITE_NETLOC='testserver')
def test_organizer_login_can_change_email_and_password(authenticated_client, user, login_data):
    login_data['email'] = 'new-login@example.com'
    response = authenticated_client.post(reverse('orga:user.view'), login_data, secure=True)

    assert response.status_code == 302
    user.refresh_from_db()
    assert user.email == login_data['email']
    assert user.check_password(login_data['password'])


def test_organizer_password_change_preserves_a_concurrent_email_change(user, login_data):
    form = LoginInfoForm(user=user, data=login_data)
    assert form.is_valid()
    User.objects.filter(pk=user.pk).update(email='changed-elsewhere@example.com')

    assert form.save()
    user.refresh_from_db()
    assert user.email == 'changed-elsewhere@example.com'
    assert user.check_password(login_data['password'])


def test_user_full_save_retries_after_generated_code_collision(user):
    existing = User.objects.create_user(email='existing@example.com')
    user.code = existing.code
    user.email = 'updated@example.com'
    user.save()

    user.refresh_from_db()
    assert user.code and user.code != existing.code
    assert user.email == 'updated@example.com'


@pytest.mark.parametrize('stale_precheck', [False, True])
def test_user_full_save_propagates_duplicate_email_without_retrying_code(user, mocker, stale_precheck):
    existing = User.objects.create_user(email='existing@example.com')
    original_email = user.email
    original_code = user.code
    assign_code = mocker.spy(User, 'assign_code')
    if stale_precheck:
        mocker.patch('eventyay.eventyay_common.services.email.is_email_claimed_elsewhere', return_value=False)

    user.email = existing.email
    with pytest.raises(IntegrityError) as exc_info:
        user.save()

    if stale_precheck:
        assert not isinstance(exc_info.value, EmailOwnershipConflict)
        assert isinstance(exc_info.value.__cause__, UniqueViolation)
        assert exc_info.value.__cause__.diag.constraint_name == 'base_user_email_key'
    else:
        assert isinstance(exc_info.value, EmailOwnershipConflict)
    assert assign_code.call_count == 0
    assert user.code == original_code
    user.refresh_from_db()
    assert user.email == original_email
    assert user.code == original_code


def test_user_create_and_save_reject_verified_secondary_email(user, mocker):
    email = 'verified-sec@example.com'
    EmailAddress.objects.create(user=user, email=email, verified=True)
    schedule = mocker.patch('eventyay.base.services.user.schedule_account_hash_update')

    with pytest.raises(EmailOwnershipConflict) as create_exc:
        User.objects.create_user(email=email.upper(), password='unique-password-776!')
    assert str(create_exc.value) == str(EMAIL_UNAVAILABLE)
    assert not User.objects.filter(email=email).exists()
    assert not NotificationSetting.objects.filter(user__email=email).exists()

    other = User.objects.create_user(email='other@example.com')
    schedule.reset_mock()
    other.email = email.upper()
    with pytest.raises(EmailOwnershipConflict):
        other.save(update_fields=['email'])
    other.refresh_from_db()
    assert other.email == 'other@example.com'
    assert schedule.call_count == 0


def test_user_save_allows_own_secondary_and_pending_secondary(user):
    pending = 'pending-sec@example.com'
    own_sec = 'own-sec@example.com'
    EmailAddress.objects.create(user=user, email=pending, verified=False)
    EmailAddress.objects.create(user=user, email=own_sec, verified=True)

    claimant = User.objects.create_user(email=pending)
    assert claimant.email == pending

    user.email = own_sec.upper()
    user.save(update_fields=['email'])
    user.refresh_from_db()
    assert user.email == own_sec


def test_legacy_conflicting_account_allows_unchanged_and_unrelated_saves(user, mocker):
    other = User.objects.create_user(email='other@example.com')
    EmailAddress.objects.create(user=other, email=user.email, verified=True)
    original_email = user.email

    lock_spy = mocker.patch('eventyay.eventyay_common.services.email.lock_email')
    deferred = User.objects.only('pk', 'fullname').get(pk=user.pk)
    deferred.fullname = 'Deferred Name'
    deferred.save()
    assert lock_spy.call_count == 0
    user.refresh_from_db()
    assert user.fullname == 'Deferred Name'
    assert user.email == original_email

    loaded = User.objects.get(pk=user.pk)
    User.objects.filter(pk=user.pk).update(email='concurrent@example.com')
    loaded.fullname = 'Full Save Name'
    loaded.save()
    assert lock_spy.call_count == 0

    # An explicit email write still checks the current database value after a concurrent change.
    loaded.email = original_email.upper()
    with pytest.raises(EmailOwnershipConflict):
        loaded.save(update_fields=['email'])
    loaded.refresh_from_db()
    assert loaded.fullname == 'Full Save Name'
    assert loaded.email == 'concurrent@example.com'


def test_unsaved_instance_with_pk_still_checks_email_ownership(user):
    owner = User.objects.create_user(email='owner@example.com')
    email = 'verified-sec@example.com'
    EmailAddress.objects.create(user=owner, email=email, verified=True)
    original_email = user.email

    detached = User(pk=user.pk, email=email)
    with pytest.raises(EmailOwnershipConflict) as exc_info:
        detached.save(update_fields=['email'])
    assert is_email_conflict_error(exc_info.value)

    user.refresh_from_db()
    assert user.email == original_email


def test_user_save_rejects_verified_secondary_with_deferred_event(user):
    owner = User.objects.create_user(email='owner@example.com')
    email = 'verified-sec@example.com'
    EmailAddress.objects.create(user=owner, email=email, verified=True)
    original_email = user.email

    deferred = User.objects.only('pk', 'email').get(pk=user.pk)
    deferred.email = email.upper()
    with pytest.raises(EmailOwnershipConflict):
        deferred.save()

    user.refresh_from_db()
    assert user.email == original_email


def test_event_identity_rejects_verified_secondary_email(event):
    owner = User.objects.create_user(email='owner@example.com')
    email = 'verified-sec@example.com'
    EmailAddress.objects.create(user=owner, email=email, verified=True)

    with scope(event=event):
        with pytest.raises(EmailOwnershipConflict):
            User.objects.create_user(email=email, event=event)
        assert not User.objects.filter(email=email).exists()

        persona = User.objects.create_user(email='persona@example.com', event=event)
        persona.email = email.upper()
        with pytest.raises(EmailOwnershipConflict):
            persona.save(update_fields=['email'])
        persona.refresh_from_db()
        assert persona.email == 'persona@example.com'

        # Existing event-only changes without rewriting email remain allowed.
        persona.event = None
        persona.save(update_fields=['event'])
        persona.refresh_from_db()
        assert persona.event_id is None


def test_cfp_user_form_success_and_verified_secondary_conflicts(user, event, rf, mocker):
    new_email = 'fresh-speaker@example.com'
    success_form = UserForm(
        event=event,
        data={
            'register_name': 'Fresh Speaker',
            'register_email': new_email.upper(),
            'register_password': 'Strong-Password-123!',
            'register_password_repeat': 'Strong-Password-123!',
        },
    )
    assert success_form.is_valid()
    uid = success_form.save()
    created_user = User.objects.get(pk=uid)
    assert created_user.email == new_email
    assert created_user.fullname == 'Fresh Speaker'

    email = 'verified-sec@example.com'
    EmailAddress.objects.create(user=user, email=email, verified=True)

    form = UserForm(
        event=event,
        data={
            'register_name': 'New Speaker',
            'register_email': email.upper(),
            'register_password': 'Strong-Password-123!',
            'register_password_repeat': 'Strong-Password-123!',
        },
    )
    assert not form.is_valid()
    assert form.has_error('register_email', 'email_taken')
    assert str(form.errors['register_email'][0]) == str(EMAIL_UNAVAILABLE)

    # Exercise the real save-time conflict path when pre-validation passed.
    mocker.patch.object(UserForm, '_clean_register')
    race_form = UserForm(
        event=event,
        data={
            'register_name': 'New Speaker',
            'register_email': email.upper(),
            'register_password': 'Strong-Password-123!',
            'register_password_repeat': 'Strong-Password-123!',
        },
    )
    assert race_form.is_valid()
    with pytest.raises(ValidationError) as exc_info:
        race_form.save()
    assert exc_info.value.error_dict['register_email'][0].code == 'email_taken'
    assert str(exc_info.value.error_dict['register_email'][0].message) == str(EMAIL_UNAVAILABLE)
    assert not User.objects.filter(email=email).exists()

    # UserStep.done() revalidates and preserves register_email/email_taken.
    mocker.stopall()
    step = UserStep(event=event)
    request = rf.get('/')
    request.user = type('Anon', (), {'is_authenticated': False})()
    mocker.patch.object(step, 'get_form', return_value=UserForm(
        event=event,
        data={
            'register_name': 'New Speaker',
            'register_email': email.upper(),
            'register_password': 'Strong-Password-123!',
            'register_password_repeat': 'Strong-Password-123!',
        },
    ))
    with pytest.raises(ValidationError) as step_exc:
        step.done(request)
    assert step_exc.value.error_dict['register_email'][0].code == 'email_taken'
    assert str(step_exc.value.error_dict['register_email'][0].message) == str(EMAIL_UNAVAILABLE)


def test_speaker_create_does_not_attach_late_unrelated_owner(speaker_orga_client, event, mocker):
    email = 'late-unrelated@example.com'
    clean_email = SpeakerProfileForm.clean_email

    def create_unrelated_after_clean(form):
        result = clean_email(form)
        User.objects.create_user(email=email, fullname='Unrelated Person')
        return result

    mocker.patch.object(SpeakerProfileForm, 'clean_email', create_unrelated_after_clean)
    response = speaker_orga_client.post(
        f'{event.orga_urls.speakers}new/',
        {
            'fullname': 'New Speaker',
            'email': email,
            'biography': 'Speaker bio',
            'social_links-TOTAL_FORMS': '0',
            'social_links-INITIAL_FORMS': '0',
            'social_links-MIN_NUM_FORMS': '0',
            'social_links-MAX_NUM_FORMS': '1000',
        },
    )

    assert response.status_code == 200
    assert 'email' in response.context['form'].errors
    unrelated = User.objects.get(email=email)
    with scope(event=event):
        assert not SpeakerProfile.objects.filter(event=event, user=unrelated).exists()


def test_admin_user_edit_and_create_reject_verified_secondary_email(client, user, mocker):
    admin = User.objects.create_user(
        email='admin-edit@example.com',
        password='admin-password-123!',
        is_administrator=True,
        is_staff=True,
    )
    email = 'verified-sec@example.com'
    EmailAddress.objects.create(user=user, email=email, verified=True)
    target = User.objects.create_user(email='target-edit@example.com')

    form = UserEditForm(
        instance=target,
        data={
            'fullname': 'Target',
            'locale': target.locale,
            'timezone': target.timezone,
            'email': email.upper(),
            'is_active': True,
        },
    )
    assert not form.is_valid()
    assert form.has_error('email', 'email_taken')
    assert str(form.errors['email'][0]) == str(EMAIL_UNAVAILABLE)

    client.force_login(admin)
    session = client.session
    session['eventyay_auth_login_time'] = int(time.time())
    session.save()
    StaffSession.objects.create(user=admin, date_start=admin.date_joined, session_key=session.session_key)

    mocker.patch.object(UserEditForm, 'clean_email', lambda self: email.upper())
    response = client.post(
        reverse('eventyay_admin:admin.users.edit', kwargs={'id': target.pk}),
        {
            'fullname': 'Target',
            'locale': target.locale,
            'timezone': target.timezone,
            'email': email.upper(),
            'is_active': True,
        },
    )
    assert response.status_code == 200
    assert response.context['form'].has_error('email', 'email_taken')
    assert str(response.context['form'].errors['email'][0]) == str(EMAIL_UNAVAILABLE)
    target.refresh_from_db()
    assert target.email == 'target-edit@example.com'


def test_submission_add_speaker_rejects_verified_secondary_email(speaker_orga_client, event, user, mocker):
    with scope(event=event):
        submission = Submission.objects.create(
            event=event,
            title='Proposal',
            submission_type=event.cfp.default_type,
        )
    email = 'verified-sec@example.com'
    EmailAddress.objects.create(user=user, email=email, verified=True)

    with scope(event=event):
        form = AddSpeakerForm(
            event=event,
            submission=submission,
            require_name=True,
            data={'email': email.upper(), 'name': 'New Speaker', 'biography': 'Bio'},
        )
        assert not form.is_valid()
    assert form.has_error('email', 'email_taken')
    assert str(form.errors['email'][0]) == str(EMAIL_UNAVAILABLE)

    mocker.patch.object(AddSpeakerForm, 'clean', lambda self: self.cleaned_data)
    with scope(event=event):
        url = submission.orga_urls.speakers
    response = speaker_orga_client.post(
        url,
        {'email': email.upper(), 'name': 'New Speaker', 'biography': 'Bio'},
    )
    assert response.status_code == 200
    assert response.context['form'].has_error('email', 'email_taken')
    assert str(response.context['form'].errors['email'][0]) == str(EMAIL_UNAVAILABLE)
    assert not User.objects.filter(email=email).exists()


@pytest.fixture
def speaker_orga_client(client, event):
    orga = User.objects.create_user(email='speaker-orga@example.com', password='orga-password-123!')
    team = event.organizer.teams.create(
        name='Speaker Orga',
        all_events=True,
        can_change_event_settings=True,
        can_change_submissions=True,
    )
    team.members.add(orga)
    client.force_login(orga)
    return client


@pytest.mark.parametrize('race', [False, True])
def test_speaker_create_rejects_verified_secondary_email(speaker_orga_client, event, user, mocker, race):
    email = 'verified-sec@example.com'
    EmailAddress.objects.create(user=user, email=email, verified=True)
    if race:
        mocker.patch.object(SpeakerProfileForm, 'clean_email', lambda self: email.upper())

    response = speaker_orga_client.post(
        f'{event.orga_urls.speakers}new/',
        {
            'fullname': 'New Speaker',
            'email': email.upper(),
            'biography': 'Speaker bio',
            'social_links-TOTAL_FORMS': '0',
            'social_links-INITIAL_FORMS': '0',
            'social_links-MIN_NUM_FORMS': '0',
            'social_links-MAX_NUM_FORMS': '1000',
        },
    )

    assert response.status_code == 200
    assert response.context['form'].has_error('email', 'email_taken')
    assert str(response.context['form'].errors['email'][0]) == str(EMAIL_UNAVAILABLE)
    assert not User.objects.filter(email=email).exists()


@pytest.mark.parametrize('race', [False, True])
def test_speaker_detail_rejects_verified_secondary_email(speaker_orga_client, event, user, mocker, race):
    owner = User.objects.create_user(email='owner@example.com')
    email = 'verified-sec@example.com'
    EmailAddress.objects.create(user=owner, email=email, verified=True)
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=user, display_name='Speaker')
    original_email = user.email
    if race:
        mocker.patch.object(SpeakerProfileForm, 'clean_email', lambda self: email.upper())

    response = speaker_orga_client.post(
        profile.orga_urls.edit,
        {
            'fullname': 'Speaker',
            'email': email.upper(),
            'biography': 'Speaker bio',
            'social_links-TOTAL_FORMS': '0',
            'social_links-INITIAL_FORMS': '0',
            'social_links-MIN_NUM_FORMS': '0',
            'social_links-MAX_NUM_FORMS': '1000',
        },
    )

    assert response.status_code == 200
    assert response.context['form'].has_error('email', 'email_taken')
    assert str(response.context['form'].errors['email'][0]) == str(EMAIL_UNAVAILABLE)
    user.refresh_from_db()
    assert user.email == original_email


def test_speaker_detail_allows_unchanged_legacy_conflict(speaker_orga_client, event, user):
    owner = User.objects.create_user(email='owner@example.com')
    EmailAddress.objects.create(user=owner, email=user.email, verified=True)
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=user, display_name='Speaker')

    response = speaker_orga_client.post(
        profile.orga_urls.edit,
        {
            'fullname': 'Updated speaker',
            'email': user.email,
            'biography': 'Speaker bio',
            'social_links-TOTAL_FORMS': '0',
            'social_links-INITIAL_FORMS': '0',
        },
    )

    assert response.status_code == 302
    with scope(event=event):
        profile.refresh_from_db()
    assert profile.display_name == 'Updated speaker'


@pytest.mark.parametrize('race', [False, True])
def test_legacy_invite_registration_rejects_verified_secondary_email(client, organizer, user, mocker, race):
    email = 'verified-sec@example.com'
    EmailAddress.objects.create(user=user, email=email, verified=True)
    team = organizer.teams.create(name='Helpers')
    inv = TeamInvite.objects.create(team=team, email=email)
    if race:
        mocker.patch.object(RegistrationForm, 'clean_email', lambda self: email)

    response = client.post(
        reverse('eventyay_common:auth.invite', kwargs={'token': inv.token}),
        {'password': 'Sup3r-Secret-Passw0rd!', 'password_repeat': 'Sup3r-Secret-Passw0rd!'},
    )

    assert response.status_code == 200
    assert response.context['form'].has_error('email', 'email_taken')
    assert str(response.context['form'].errors['email'][0]) == str(EMAIL_UNAVAILABLE)
    assert not User.objects.filter(email=email).exists()
    inv.refresh_from_db()
    assert inv.user_id is None


@pytest.mark.parametrize('claim_after_validation', [False, True])
def test_speaker_api_update_reports_email_ownership_conflict(event, user, claim_after_validation):
    email = 'speaker-api-claim@example.com'
    owner = User.objects.create_user(email='owner@example.com')
    with scope(event=event):
        profile = SpeakerProfile.objects.create(event=event, user=user, display_name='Speaker')
        serializer = SpeakerUpdateSerializer(
            instance=profile, data={'email': email, 'fullname': 'New name'}, partial=True, context={'event': event}
        )
        if claim_after_validation:
            assert serializer.is_valid(), serializer.errors
        EmailAddress.objects.create(user=owner, email=email, verified=True)

        with pytest.raises(APIValidationError) as exc_info:
            if claim_after_validation:
                serializer.save()
            else:
                serializer.is_valid(raise_exception=True)

        assert exc_info.value.detail == {'email': [str(EMAIL_UNAVAILABLE)]}
        profile.refresh_from_db()
        assert profile.display_name == 'Speaker'
    user.refresh_from_db()
    assert user.email != email


def test_add_speaker_api_reports_email_ownership_conflict(client, event, user, team, allow_all_entitlements):
    team.can_change_submissions = True
    team.save(update_fields=['can_change_submissions'])
    token = UserApiToken.objects.create(name='Add speaker', user=user, endpoints={'submissions': ['actions']})
    email = 'add-speaker-api-claim@example.com'
    owner = User.objects.create_user(email='owner@example.com')
    EmailAddress.objects.create(user=owner, email=email, verified=True)
    with scope(event=event):
        token.events.set([event])
        submission = Submission.objects.create(event=event, submission_type=event.cfp.default_type, title='Talk')

    response = client.post(
        f'{event.api_urls.submissions}{submission.code}/add-speaker/',
        data={'email': email, 'name': 'New Speaker', 'biography': 'Bio'},
        content_type='application/json',
        headers={'Authorization': f'Token {token.token}'},
    )

    assert response.status_code == 400
    assert response.json() == {'email': [str(EMAIL_UNAVAILABLE)]}
    assert not User.objects.filter(email=email).exists()
