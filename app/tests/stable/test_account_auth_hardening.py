from datetime import timedelta

import pytest
from django.utils.timezone import now

from eventyay.control.forms.server_management import ProfileForm


def test_profile_form_meta_fields_excludes_password():
    assert 'password' not in ProfileForm.Meta.fields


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
