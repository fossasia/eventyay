from datetime import timedelta

import pytest
from django.utils.timezone import now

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
def test_legacy_recover_rechecks_token_inside_row_lock(user, client, mocker):
    user.pw_reset_token = 'legacy-reset-token'
    user.pw_reset_time = now()
    user.save(update_fields=['pw_reset_token', 'pw_reset_time'])

    original_get_user = RecoverView.get_user

    def consume_token_after_unlocked_lookup(self, for_update=False):
        found = original_get_user(self, for_update=for_update)
        if not for_update:
            type(user).objects.filter(pk=user.pk).update(pw_reset_token=None, pw_reset_time=None)
        return found

    mocker.patch.object(RecoverView, 'get_user', consume_token_after_unlocked_lookup)
    response = client.post(
        '/orga/reset/legacy-reset-token',
        {'password': 'Recover-pass-111!', 'password_repeat': 'Recover-pass-111!'},
    )
    user.refresh_from_db()
    assert response.status_code == 302
    assert response.url.endswith('/orga/reset/')
    assert user.check_password('testpass123')
    assert not user.check_password('Recover-pass-111!')
