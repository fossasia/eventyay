from collections import OrderedDict

import pytest
from bs4 import BeautifulSoup
from django import forms

from eventyay.base.auth import BaseAuthBackend
from eventyay.base.forms.auth import ReauthForm
from eventyay.base.models import User


pytestmark = pytest.mark.django_db

WRONG_PASSWORD_ERROR = 'The password you entered was invalid, please try again.'
UNKNOWN_CREDENTIALS_ERROR = 'This combination of credentials is not known to our system.'


class TokenAuthBackend(BaseAuthBackend):
    identifier = 'token_test'
    verbose_name = 'Token Test'

    @property
    def login_form_fields(self) -> dict:
        return OrderedDict([('token', forms.CharField(max_length=64))])

    def form_authenticate(self, request, form_data):
        return None


@pytest.fixture
def user():
    return User.objects.create_user('reauth@example.com', 'correct-password')


def test_wrong_password_displays_single_password_error_in_form(client, user):
    client.force_login(user)

    response = client.post('/control/reauth/?next=/control/', {'password': 'wrong-password'})

    assert response.status_code == 200
    doc = BeautifulSoup(response.content, 'lxml')
    alerts = [alert.get_text(' ', strip=True) for alert in doc.select('.alert-danger')]
    assert len(alerts) == 1
    assert WRONG_PASSWORD_ERROR in alerts[0]
    assert doc.select_one('form.form-signin .alert-danger') is not None
    assert UNKNOWN_CREDENTIALS_ERROR not in response.content.decode()


def test_correct_password_reauth_succeeds(client, user):
    client.force_login(user)

    response = client.post('/control/reauth/?next=/control/', {'password': 'correct-password'})

    assert response.status_code == 302
    assert response['Location'] == '/control/'


def test_multi_field_backend_keeps_generic_credentials_error(client, settings):
    settings.EVENTYAY_AUTH_BACKENDS = (
        *settings.EVENTYAY_AUTH_BACKENDS,
        'tests.tickets.testdummy.auth.TestFormAuthBackend',
    )
    backend_user = User.objects.create_user('foo@example.com', None, auth_backend='test_form')
    client.force_login(backend_user)

    response = client.post('/control/reauth/?next=/control/', {'username': 'wrong', 'password': 'wrong'})

    assert response.status_code == 200
    doc = BeautifulSoup(response.content, 'lxml')
    alerts = [alert.get_text(' ', strip=True) for alert in doc.select('.alert-danger')]
    assert len(alerts) == 1
    assert UNKNOWN_CREDENTIALS_ERROR in alerts[0]
    assert doc.select_one('form.form-signin .alert-danger') is not None
    assert WRONG_PASSWORD_ERROR not in response.content.decode()


def test_non_password_backend_keeps_generic_credentials_error(rf, user):
    request = rf.post('/control/reauth/', {'token': 'invalid'})
    form = ReauthForm(
        backend=TokenAuthBackend(),
        user=user,
        request=request,
        data=request.POST,
    )

    assert not form.is_valid()
    errors = form.non_field_errors()
    assert len(errors) == 1
    assert UNKNOWN_CREDENTIALS_ERROR in errors[0]
