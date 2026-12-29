import pytest
from django.urls import reverse

from eventyay.base.models import User


@pytest.mark.django_db
@pytest.mark.parametrize('url_name', ['control:events.typeahead', 'control:nav.typeahead', 'orga:nav.typeahead'])
@pytest.mark.parametrize('page', ['0', '-1', 'abc', '99999999999999999999'])
def test_typeahead_handles_out_of_range_page(client, url_name, page):
    client.force_login(User.objects.create_user('dummy@dummy.dummy', 'dummy'))

    response = client.get(reverse(url_name), {'page': page})

    assert response.status_code == 200
