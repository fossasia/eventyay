import json

import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.urls import reverse
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Event, Question


CUSTOMER_FIELDS = ['order_email', 'order_phone', 'name_address']


@pytest.fixture
def questions(event):
    with scope(organizer=event.organizer, event=event):
        return [
            Question.objects.create(event=event, question='Dietary needs', type=Question.TYPE_STRING, position=0),
            Question.objects.create(event=event, question='T-shirt size', type=Question.TYPE_STRING, position=1),
        ]


def _url(event, name):
    return reverse(name, kwargs={'organizer': event.organizer.slug, 'event': event.slug})


def _sortable_lists(client, event):
    response = client.get(_url(event, 'control:event.products.orderforms'))
    assert response.status_code == 200
    return BeautifulSoup(response.content.decode(), 'lxml').select('tbody[data-dnd-url]')


def _row_ids(tbody):
    return [row['data-dnd-id'] for row in tbody.select('tr[data-dnd-id]')]


def _post_order(client, event, ids):
    return client.post(
        _url(event, 'control:event.products.questions.reorder'),
        data=json.dumps({'ids': ids}),
        content_type='application/json',
    )


def _saved_system_order(event):
    with scopes_disabled():
        return Event.objects.get(pk=event.pk).settings.system_question_order


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_order_form_rows_use_rooms_and_stages_handle(organizer_client, event, questions):
    customer, attendee = _sortable_lists(organizer_client, event)

    reorder_url = _url(event, 'control:event.products.questions.reorder')
    assert customer['data-dnd-url'] == attendee['data-dnd-url'] == reorder_url
    assert _row_ids(customer) == CUSTOMER_FIELDS
    assert {str(q.pk) for q in questions} <= set(_row_ids(attendee))

    for row in customer.select('tr[data-dnd-id]') + attendee.select('tr[data-dnd-id]'):
        handles = row.select('button.dragsort-handle.dragsort-button')
        assert len(handles) == 1, row['data-dnd-id']
        # The handle sits in the row's name cell on the left, like Rooms & Stages.
        assert handles[0].find_parent(['th', 'td']) is row.find(['th', 'td'])
        assert handles[0]['type'] == 'button', 'must not submit the order form'
        assert handles[0]['aria-label'] == 'Move item'
        assert handles[0].find('svg') is not None
        assert row.select('.fa-arrows') == []

    # The handle's name must not leak into the names of controls labelled by the row header.
    labelled = customer.select('[aria-labelledby]') + attendee.select('[aria-labelledby]')
    assert labelled
    for control in labelled:
        label = control.find_parent('tbody').find(id=control['aria-labelledby'])
        assert label is not None, control['aria-labelledby']
        assert label.select('.dragsort-handle') == []
        assert label.get_text(strip=True)


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_reordering_attendee_fields_saves_questions_and_system_order(organizer_client, event, questions):
    dietary, shirt = questions
    ids = ['company', str(shirt.pk), 'attendee_name_parts', 'attendee_email', str(dietary.pk), 'job_title', 'street']

    response = _post_order(organizer_client, event, ids)

    assert response.status_code == 200
    with scope(organizer=event.organizer, event=event):
        dietary.refresh_from_db()
        shirt.refresh_from_db()
    assert (shirt.position, dietary.position) == (1, 4)
    saved = _saved_system_order(event)
    assert saved['company'] == 0
    assert saved['attendee_name_parts'] == 2
    assert saved['street'] == 6

    _customer, attendee = _sortable_lists(organizer_client, event)
    assert _row_ids(attendee) == ids


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_reordering_customer_fields_saves_system_order(organizer_client, event):
    ids = ['order_phone', 'name_address', 'order_email']

    response = _post_order(organizer_client, event, ids)

    assert response.status_code == 200
    saved = _saved_system_order(event)
    assert [saved[field] for field in ids] == [0, 1, 2]

    customer, _attendee = _sortable_lists(organizer_client, event)
    assert _row_ids(customer) == ids
