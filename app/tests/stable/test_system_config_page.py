"""The System information page must tell admins which settings files were loaded."""

import pytest
from bs4 import BeautifulSoup
from django.urls import reverse

from eventyay.base.models.auth import StaffSession


LOADED_TEXT = 'Settings have been loaded from:'
NOT_FOUND_TEXT = 'No settings files were found'


@pytest.fixture
def admin_client(client, staff_user):
    client.force_login(staff_user)
    StaffSession.objects.create(user=staff_user, session_key=client.session.session_key)
    return client


def settings_paragraph(client):
    response = client.get(reverse('eventyay_admin:admin.config'))
    assert response.status_code == 200
    page = BeautifulSoup(response.content, 'lxml')
    return page.find('h2', string='Settings').find_next_sibling('p')


@pytest.mark.django_db
def test_lists_the_loaded_settings_files(admin_client):
    paragraph = settings_paragraph(admin_client)

    files = [code.get_text(strip=True) for code in paragraph.select('code')]
    assert LOADED_TEXT in paragraph.get_text()
    assert files
    assert files[0].endswith('eventyay/config/eventyay.testing.toml')


@pytest.mark.django_db
def test_says_so_when_no_settings_file_was_loaded(admin_client, settings):
    settings.LOADED_FILES = ()

    text = settings_paragraph(admin_client).get_text()
    assert NOT_FOUND_TEXT in text
    assert LOADED_TEXT not in text
