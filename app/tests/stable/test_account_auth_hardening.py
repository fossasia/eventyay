from datetime import timedelta

import pytest
from allauth.account.models import EmailAddress
from django.urls import reverse
from django.utils.timezone import now

from eventyay.base.models import User
from eventyay.control.forms.server_management import ProfileForm
from eventyay.orga.views.auth import RecoverView


def test_profile_form_meta_fields_excludes_password():
    assert 'password' not in ProfileForm.Meta.fields


@pytest.mark.django_db
def test_profile_form_save_keeps_password_hash_on_email_edit(user):
    original_hash = user.password
    form = ProfileForm(data={'email': 'changed@example.com', 'password': 'testpass123'}, instance=user)
    assert form.is_valid(), form.errors
    form.save()
    user.refresh_from_db()
    assert user.email == 'changed@example.com'
    assert user.password == original_hash
    assert user.check_password('testpass123')


@pytest.mark.django_db
def test_profile_form_save_sets_new_password(user):
    form = ProfileForm(
        data={'email': user.email, 'password': 'testpass123', 'new_password': 'new-pass-456'},
        instance=user,
    )
    assert form.is_valid(), form.errors
    form.save()
    user.refresh_from_db()
    assert user.check_password('new-pass-456')
    assert not user.check_password('testpass123')


@pytest.mark.django_db
def test_user_save_clears_legacy_reset_token_on_email_change(user):
    user.pw_reset_token = 'legacy-reset-token'
    user.pw_reset_time = now() + timedelta(hours=2)
    user.save(update_fields=['pw_reset_token', 'pw_reset_time'])

    user.email = 'new-address@example.com'
    user.save(update_fields=['email'])

    user.refresh_from_db()
    assert user.pw_reset_token is None
    assert user.pw_reset_time is None


@pytest.mark.django_db
def test_user_save_clears_reset_token_on_event_user_email_change(event):
    speaker = User.objects.create(email='speaker@example.com', event=event, fullname='Speaker')
    speaker.pw_reset_token = 'event-reset-token'
    speaker.pw_reset_time = now() + timedelta(hours=2)
    speaker.save(update_fields=['pw_reset_token', 'pw_reset_time'])

    speaker.email = 'speaker-new@example.com'
    speaker.save(update_fields=['email'])

    speaker.refresh_from_db()
    assert speaker.pw_reset_token is None
    assert speaker.pw_reset_time is None


@pytest.mark.django_db
def test_user_save_clears_reset_token_when_blank_email_changes():
    user = User.objects.create(email=None, fullname='No Email')
    user.pw_reset_token = 'blank-email-token'
    user.pw_reset_time = now() + timedelta(hours=2)
    user.save(update_fields=['pw_reset_token', 'pw_reset_time'])

    user.email = 'now-set@example.com'
    user.save(update_fields=['email'])

    user.refresh_from_db()
    assert user.pw_reset_token is None
    assert user.pw_reset_time is None


@pytest.mark.django_db
def test_partial_wikimedia_save_keeps_reset_token_when_email_is_stale(user):
    user.pw_reset_token = 'fresh-reset-token'
    user.pw_reset_time = now() + timedelta(hours=2)
    user.save(update_fields=['pw_reset_token', 'pw_reset_time'])

    stale = User.objects.get(pk=user.pk)
    user.email = 'changed@example.com'
    user.save(update_fields=['email'])
    user.pw_reset_token = 'fresh-reset-token'
    user.pw_reset_time = now() + timedelta(hours=2)
    user.save(update_fields=['pw_reset_token', 'pw_reset_time'])

    stale.wikimedia_username = 'wiki-user'
    stale.save(update_fields=['wikimedia_username'])

    user.refresh_from_db()
    assert user.email == 'changed@example.com'
    assert user.pw_reset_token == 'fresh-reset-token'


@pytest.mark.django_db
def test_legacy_reset_link_invalid_after_primary_email_update(user, client):
    user.pw_reset_token = 'legacy-reset-token'
    user.pw_reset_time = now() + timedelta(hours=2)
    user.save(update_fields=['pw_reset_token', 'pw_reset_time'])

    user.email = 'updated@example.com'
    user.save(update_fields=['email'])

    response = client.get('/orga/reset/legacy-reset-token')
    assert response.status_code == 302
    assert not user.__class__.objects.filter(pw_reset_token='legacy-reset-token').exists()


@pytest.mark.django_db
def test_primary_email_change_invalidates_legacy_reset_links(user, event, client):
    EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
    new_email = 'workflow-primary@example.com'
    EmailAddress.objects.create(user=user, email=new_email, verified=True)
    user.pw_reset_token = 'workflow-reset-token'
    user.pw_reset_time = now() + timedelta(hours=2)
    user.save(update_fields=['pw_reset_token', 'pw_reset_time'])

    client.force_login(user)
    assert (
        client.post(
            reverse('eventyay_common:account.email'),
            {'email': new_email, 'action_primary': ''},
            secure=True,
        ).status_code
        == 302
    )

    user.refresh_from_db()
    assert user.email == new_email
    assert user.pw_reset_token is None
    assert user.pw_reset_time is None

    client.logout()
    orga = client.get('/orga/reset/workflow-reset-token')
    speaker = client.get(f'/{event.organizer.slug}/{event.slug}/reset/workflow-reset-token')
    assert orga.status_code == 302
    assert speaker.status_code == 302
    assert user.__class__.objects.filter(pk=user.pk, pw_reset_token=None).exists()


@pytest.mark.django_db
def test_legacy_recover_rechecks_token_inside_row_lock(user, client, mocker):
    user.pw_reset_token = 'legacy-reset-token'
    user.pw_reset_time = now()
    user.save(update_fields=['pw_reset_token', 'pw_reset_time'])

    original_get_user = RecoverView.get_user
    locked_lookup = {'called': False}

    def consume_token_on_locked_lookup(self, for_update=False):
        if for_update:
            locked_lookup['called'] = True
            type(user).objects.filter(pk=user.pk).update(pw_reset_token=None, pw_reset_time=None)
        return original_get_user(self, for_update=for_update)

    mocker.patch.object(RecoverView, 'get_user', consume_token_on_locked_lookup)
    response = client.post(
        '/orga/reset/legacy-reset-token',
        {'password': 'Recover-pass-111!', 'password_repeat': 'Recover-pass-111!'},
    )
    user.refresh_from_db()
    assert locked_lookup['called']
    assert response.status_code == 302
    assert response.url.endswith('/orga/reset/')
    assert user.check_password('testpass123')
    assert not user.check_password('Recover-pass-111!')
