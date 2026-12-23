import pytest
from django.urls import reverse


@pytest.mark.django_db
def test_reauth_with_whitespace_only_password_shows_field_error(authenticated_client):
    response = authenticated_client.post(reverse('control:user.reauth'), {'password': '   '})

    assert response.status_code == 200
    assert 'This field is required.' in response.content.decode()
    assert 'eventyay_auth_login_time' not in authenticated_client.session


@pytest.mark.django_db
def test_reauth_with_correct_password_still_continues(authenticated_client):
    response = authenticated_client.post(reverse('control:user.reauth'), {'password': 'testpass123'})

    assert response.status_code == 302
    assert 'eventyay_auth_login_time' in authenticated_client.session
