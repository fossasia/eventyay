import pytest
from bs4 import BeautifulSoup

from eventyay.base.models import User


pytestmark = pytest.mark.django_db

WRONG_PASSWORD_ERROR = 'The password you entered was invalid, please try again.'
UNKNOWN_CREDENTIALS_ERROR = 'This combination of credentials is not known to our system.'


@pytest.fixture
def user():
    return User.objects.create_user('reauth@example.com', 'correct-password')


def test_wrong_password_shows_one_error_inside_the_form(client, user):
    client.force_login(user)

    response = client.post('/control/reauth/?next=/control/', {'password': 'wrong-password'})

    assert response.status_code == 200
    doc = BeautifulSoup(response.content, 'lxml')
    errors = [alert.get_text(' ', strip=True) for alert in doc.select('.alert-danger')]
    assert len(errors) == 1
    assert WRONG_PASSWORD_ERROR in errors[0]
    assert doc.select_one('form.form-signin .alert-danger') is not None
    assert UNKNOWN_CREDENTIALS_ERROR not in response.content.decode()


def test_correct_password_continues(client, user):
    client.force_login(user)

    response = client.post('/control/reauth/?next=/control/', {'password': 'correct-password'})

    assert response.status_code == 302
    assert response['Location'] == '/control/'
