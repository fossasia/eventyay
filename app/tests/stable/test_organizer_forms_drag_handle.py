import pytest
from bs4 import BeautifulSoup
from django.urls import reverse

from eventyay.base.models.auth import StaffSession
from eventyay.base.models.organizer_request import OrganizerRequestQuestion
from eventyay.base.settings import GlobalSettingsObject


@pytest.mark.django_db
def test_organizer_forms_uses_left_vertical_drag_handle(staff_client, staff_user):
    StaffSession.objects.create(user=staff_user, session_key=staff_client.session.session_key)
    GlobalSettingsObject().settings.set('organizer_request_enabled', True)
    OrganizerRequestQuestion.objects.create(
        label='Organization website',
        variant=OrganizerRequestQuestion.Variant.STRING,
        active=True,
        required=False,
        position=100,
    )

    url = reverse('eventyay_admin:admin.organizer_forms')
    response = staff_client.get(url)
    assert response.status_code == 200

    soup = BeautifulSoup(response.content.decode(), 'html.parser')
    tbody = soup.select_one('tbody[dragsort-url]')
    assert tbody is not None
    assert tbody['dragsort-url'] == reverse('eventyay_admin:admin.organizer_forms.order')

    rows = tbody.select('tr[dragsort-id]')
    assert len(rows) > 1
    for row in rows:
        first_cell = row.find(['td', 'th'], recursive=False)
        assert first_cell is not None
        assert 'drag-handle-cell' in first_cell.get('class', [])
        handle = first_cell.select_one('button.dragsort-button.organizer-form-drag-handle')
        assert handle is not None
        assert handle.get('draggable') == 'true'
        assert handle.find('svg') is not None
        assert len(handle.select('svg circle')) == 6

    assert soup.select_one('.fa-arrows') is None


@pytest.mark.django_db
def test_organizer_forms_order_persists_and_survives_reload(staff_client, staff_user):
    StaffSession.objects.create(user=staff_user, session_key=staff_client.session.session_key)
    GlobalSettingsObject().settings.set('organizer_request_enabled', True)
    question = OrganizerRequestQuestion.objects.create(
        label='Event frequency',
        variant=OrganizerRequestQuestion.Variant.STRING,
        active=True,
        required=False,
        position=100,
    )

    forms_url = reverse('eventyay_admin:admin.organizer_forms')
    initial_response = staff_client.get(forms_url)
    assert initial_response.status_code == 200
    initial_tokens = [row['sort_id'] for row in initial_response.context['field_rows']]
    custom_token = f'question:{question.pk}'
    assert custom_token in initial_tokens

    reordered_tokens = [custom_token] + [token for token in initial_tokens if token != custom_token]
    order_url = reverse('eventyay_admin:admin.organizer_forms.order')
    save_response = staff_client.post(
        order_url,
        {'order': ','.join(reordered_tokens)},
        HTTP_X_REQUESTED_WITH='XMLHttpRequest',
    )
    assert save_response.status_code == 200
    assert save_response.json() == {'ok': True}

    reloaded = staff_client.get(forms_url)
    assert reloaded.status_code == 200
    soup = BeautifulSoup(reloaded.content.decode(), 'html.parser')
    rendered_ids = [tr['dragsort-id'] for tr in soup.select('tbody[dragsort-url] tr[dragsort-id]')]
    assert rendered_ids == reordered_tokens
