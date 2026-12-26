import pytest
from bs4 import BeautifulSoup
from django.contrib.staticfiles import finders
from django.templatetags.static import static
from django.test import override_settings
from django.urls import reverse


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
@pytest.mark.parametrize(
    ('view', 'field'),
    [
        ('eventyay_common:organizer.edit', 'settings-region'),
        ('eventyay_common:organizer.billing', 'country'),
        ('control:organizer.giftcard.add', 'currency'),
    ],
)
def test_searchable_select_keeps_native_form_options(organizer_client, organizer, view, field):
    url = reverse(view, kwargs={'organizer': organizer.slug})
    response = organizer_client.get(url, follow=True)
    assert response.status_code == 200
    doc = BeautifulSoup(response.content, 'html.parser')
    assert doc.find('link', rel='stylesheet', href=static('common/css/searchable-select.css'))
    assert doc.find('script', src=static('common/js/searchable-select.js'))
    select = doc.select_one(f'form select[name="{field}"][data-searchable-select]')
    assert select is not None and not select.has_attr('disabled')
    assert len(select.select('option[value]:not([value=""])')) > 1
    assert select['data-search-placeholder'] == 'Search'
    if field == 'currency':
        assert select['data-empty-text'] == 'No results'
        assert finders.find('common/css/searchable-select.css')
        assert finders.find('common/js/searchable-select.js')
