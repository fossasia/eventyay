import pytest
from bs4 import BeautifulSoup
from django.urls import reverse

from eventyay.base.models.auth import StaffSession
from eventyay.base.models.organizer_request import OrganizerRequestQuestion


FORMS_URL = 'eventyay_admin:admin.organizer_forms'
ORDER_URL = 'eventyay_admin:admin.organizer_forms.order'


@pytest.fixture
def admin_client(client, staff_user):
    client.force_login(staff_user)
    StaffSession.objects.create(user=staff_user, session_key=client.session.session_key)
    return client


@pytest.fixture
def custom_question(db):
    return OrganizerRequestQuestion.objects.create(label='Expected attendance', position=100)


def field_list(client):
    response = client.get(reverse(FORMS_URL))
    assert response.status_code == 200
    return BeautifulSoup(response.content, 'lxml')


def row_ids(page):
    return [row['dragsort-id'] for row in page.select('tbody[dragsort-url] > tr[dragsort-id]')]


@pytest.mark.django_db
def test_organizer_form_rows_use_shared_drag_handle(admin_client, custom_question):
    page = field_list(admin_client)
    body = page.select_one('tbody[dragsort-url]')
    assert body['dragsort-url'] == reverse(ORDER_URL)
    assert page.select_one('thead tr > th.dragsort-handle-column:first-child')

    rows = body.select('tr[dragsort-id]')
    handles = body.select('tr[dragsort-id] > td.dragsort-handle-column:first-child > button.dragsort-button')
    assert len(handles) == len(rows) > 1
    assert all('dragsort-handle' in handle['class'] for handle in handles)
    assert all(handle.select_one('svg.dragsort-handle-icon') for handle in handles)
    assert handles[0]['aria-label'] == 'Move Your name'
    assert not body.select('.fa-arrows')


@pytest.mark.django_db
def test_builtin_rows_leave_the_settings_cell_empty(admin_client, custom_question):
    page = field_list(admin_client)
    builtin = page.select_one('tr[dragsort-id="field:name"]')
    custom = page.select_one(f'tr[dragsort-id="question:{custom_question.pk}"]')

    assert builtin.select('td')[-1].decode_contents() == ''
    actions = custom.select('td')[-1].select('a.btn')
    assert [action['aria-label'] for action in actions] == ['Edit question', 'Delete question']


@pytest.mark.django_db
def test_organizer_form_order_still_persists(admin_client):
    original = row_ids(field_list(admin_client))
    reordered = [original[1], original[0], *original[2:]]

    response = admin_client.post(
        reverse(ORDER_URL), {'order': ','.join(reordered)}, HTTP_X_REQUESTED_WITH='XMLHttpRequest'
    )

    assert response.status_code == 200
    assert row_ids(field_list(admin_client)) == reordered


@pytest.mark.django_db
def test_move_label_with_special_characters_is_escaped_once(admin_client):
    question = OrganizerRequestQuestion.objects.create(label="Terms & Conditions: what's your role?", position=100)
    page = field_list(admin_client)
    handle = page.select_one(f'tr[dragsort-id="question:{question.pk}"] button.dragsort-button')

    assert handle['aria-label'] == "Move Terms & Conditions: what's your role?"
