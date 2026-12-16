import pytest
from bs4 import BeautifulSoup
from django.urls import reverse

from eventyay.base.models.auth import StaffSession


@pytest.fixture
def admin_client(staff_client, staff_user):
    StaffSession.objects.create(user=staff_user, session_key=staff_client.session.session_key)
    return staff_client


@pytest.mark.django_db
def test_organizer_forms_rows_use_shared_drag_handle(admin_client):
    list_url = reverse('eventyay_admin:admin.organizer_forms')
    order_url = reverse('eventyay_admin:admin.organizer_forms.order')

    response = admin_client.get(list_url)
    assert response.status_code == 200
    soup = BeautifulSoup(response.content.decode(), 'lxml')
    tbody = soup.select_one(f'tbody[dragsort-url="{order_url}"]')
    assert tbody is not None

    rows = tbody.select('tr[dragsort-id]')
    assert len(rows) > 0
    for row in rows:
        handles = row.select('button.dragsort-handle.dragsort-button')
        assert len(handles) == 1, row['dragsort-id']
        handle = handles[0]
        first_cell = row.find(['th', 'td'])
        assert handle.find_parent('td') is first_cell
        assert 'dragsort-handle-column' in first_cell.get('class', [])
        assert handle['type'] == 'button'
        assert handle['draggable'] == 'true'
        assert handle['aria-label'].startswith('Move ')
        assert handle.find('svg') is not None
        assert row.select('.fa-arrows') == []

    original_ids = [row['dragsort-id'] for row in rows]
    reversed_ids = original_ids[::-1]
    reorder_response = admin_client.post(
        order_url,
        {'order': ','.join(reversed_ids)},
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
    )
    assert reorder_response.status_code == 200
    assert reorder_response.json() == {'ok': True}

    reloaded = BeautifulSoup(admin_client.get(list_url).content.decode(), 'lxml')
    reloaded_tbody = reloaded.select_one(f'tbody[dragsort-url="{order_url}"]')
    assert [row['dragsort-id'] for row in reloaded_tbody.select('tr[dragsort-id]')] == reversed_ids
