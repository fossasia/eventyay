import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import Question


CUSTOMER_FIELDS = ['order_email', 'order_phone', 'name_address']


@pytest.fixture
def questions(event):
    with scope(organizer=event.organizer, event=event):
        return [
            Question.objects.create(event=event, question='Dietary needs', type=Question.TYPE_STRING, position=0),
            Question.objects.create(event=event, question='T-shirt size', type=Question.TYPE_STRING, position=1),
        ]


def control_url(event, name):
    return reverse(name, kwargs={'organizer': event.organizer.slug, 'event': event.slug})


def sortable_lists(client, event):
    response = client.get(control_url(event, 'control:event.products.orderforms'))
    assert response.status_code == 200
    return BeautifulSoup(response.content.decode(), 'lxml').select('tbody[data-dnd-url]')


def row_ids(tbody):
    return [row['data-dnd-id'] for row in tbody.select('tr[data-dnd-id]')]


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_order_form_rows_use_rooms_and_stages_handle(organizer_client, event, questions):
    customer, attendee = sortable_lists(organizer_client, event)

    reorder_url = control_url(event, 'control:event.products.questions.reorder')
    assert customer['data-dnd-url'] == attendee['data-dnd-url'] == reorder_url
    assert row_ids(customer) == CUSTOMER_FIELDS
    assert {str(q.pk) for q in questions} <= set(row_ids(attendee))

    for row in customer.select('tr[data-dnd-id]') + attendee.select('tr[data-dnd-id]'):
        handles = row.select('button.dragsort-handle.dragsort-button')
        assert len(handles) == 1, row['data-dnd-id']
        # The handle comes before the field label and settings.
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
def test_both_sections_keep_their_order_after_reload(organizer_client, event, questions):
    customer, attendee = sortable_lists(organizer_client, event)
    customer_ids = row_ids(customer)[::-1]
    attendee_ids = row_ids(attendee)[::-1]

    response = organizer_client.post(
        control_url(event, 'control:event.products.questions.reorder'),
        data={'ids': customer_ids + attendee_ids},
        content_type='application/json',
    )

    assert response.status_code == 200
    customer, attendee = sortable_lists(organizer_client, event)
    assert row_ids(customer) == customer_ids
    assert row_ids(attendee) == attendee_ids


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_customer_only_reorder_preserves_attendee_order(organizer_client, event, questions):
    customer, attendee = sortable_lists(organizer_client, event)
    initial_customer = row_ids(customer)[::-1]
    initial_attendee = row_ids(attendee)[::-1]
    reorder_url = control_url(event, 'control:event.products.questions.reorder')

    response = organizer_client.post(
        reorder_url,
        data={'ids': initial_customer + initial_attendee},
        content_type='application/json',
    )
    assert response.status_code == 200

    updated_customer = [initial_customer[1], initial_customer[2], initial_customer[0]]
    response = organizer_client.post(
        reorder_url,
        data={'ids': updated_customer},
        content_type='application/json',
    )
    assert response.status_code == 200

    customer, attendee = sortable_lists(organizer_client, event)
    assert row_ids(customer) == updated_customer
    assert row_ids(attendee) == initial_attendee


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_attendee_only_reorder_preserves_customer_order(organizer_client, event, questions):
    customer, attendee = sortable_lists(organizer_client, event)
    initial_customer = row_ids(customer)[::-1]
    initial_attendee = row_ids(attendee)[::-1]
    reorder_url = control_url(event, 'control:event.products.questions.reorder')

    response = organizer_client.post(
        reorder_url,
        data={'ids': initial_customer + initial_attendee},
        content_type='application/json',
    )
    assert response.status_code == 200

    updated_attendee = initial_attendee[1:] + initial_attendee[:1]
    response = organizer_client.post(
        reorder_url,
        data={'ids': updated_attendee},
        content_type='application/json',
    )
    assert response.status_code == 200

    customer, attendee = sortable_lists(organizer_client, event)
    assert row_ids(attendee) == updated_attendee
    assert row_ids(customer) == initial_customer
