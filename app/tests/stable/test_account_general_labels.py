import pytest
from bs4 import BeautifulSoup
from django.urls import reverse


STATIC_HEADINGS = [
    'Email options',
    'Email Address',
    'Two-factor authentication',
    'Authorized applications',
    'Account history',
]


@pytest.mark.django_db
def test_account_general_static_headings_are_not_labels(authenticated_client):
    response = authenticated_client.get(reverse('eventyay_common:account.general'))
    assert response.status_code == 200
    doc = BeautifulSoup(response.content, 'lxml')

    labels = [label.get_text(strip=True) for label in doc.find_all('label')]
    for heading in STATIC_HEADINGS:
        assert heading in doc.stripped_strings
        assert all(heading not in label for label in labels), heading
