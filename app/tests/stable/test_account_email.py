import pytest
from allauth.account.forms import SignupForm
from allauth.account.internal.flows.email_verification_by_code import EMAIL_VERIFICATION_CODE_SESSION_KEY
from allauth.account.internal.stagekit import LOGIN_SESSION_KEY
from allauth.account.models import EmailAddress, EmailConfirmationHMAC
from bs4 import BeautifulSoup
from django.contrib import messages
from django.db import IntegrityError
from django.test import Client, override_settings
from django.urls import reverse

from eventyay.base.models import User
from eventyay.common.consts import KEY_SIGNUP_KEEP_LOGGED_IN
from eventyay.eventyay_common.forms.email import AddAccountEmailForm
from eventyay.eventyay_common.services.email import EMAIL_UNAVAILABLE
from eventyay.person.forms.auth import LoginInfoForm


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
    validate_email = SignupForm.validate_unique_email

    def claim_after_validation(form, value):
        result = validate_email(form, value)
        EmailAddress.objects.create(user=user, email=value, verified=True)
        return result

    mocker.patch.object(SignupForm, 'validate_unique_email', claim_after_validation)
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


def test_user_full_save_propagates_duplicate_email_without_retrying_code(user, mocker):
    existing = User.objects.create_user(email='existing@example.com')
    original_email = user.email
    original_code = user.code
    assign_code = mocker.spy(User, 'assign_code')

    user.email = existing.email
    with pytest.raises(IntegrityError):
        user.save()

    assert assign_code.call_count == 0
    assert user.code == original_code
    user.refresh_from_db()
    assert user.email == original_email
    assert user.code == original_code
