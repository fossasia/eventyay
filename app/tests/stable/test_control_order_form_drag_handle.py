import json
from datetime import timedelta

import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.urls import reverse
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.forms.questions import BaseQuestionsForm
from eventyay.base.models import CartPosition, Event, Event_SettingsStore, Product, Question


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


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_reordering_street_groups_address_fields_and_keeps_unrelated_positions(organizer_client, event, questions):
    event.settings.attendee_addresses_asked = True
    event.settings.system_question_order = {
        'order_email': 2,
        'zipcode': 5,
        'city': 6,
        'country': 7,
    }
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Ticket', default_price=10, admission=True)
        for q in questions:
            q.products.add(product)
        cartpos = CartPosition.objects.create(
            event=event,
            product=product,
            price=10,
            cart_id='cart-addr-group',
            country='US',
            expires=now() + timedelta(hours=1),
        )

    attendee_ids = [
        'street',
        'attendee_name_parts',
        'attendee_email',
        'company',
        'job_title',
        str(questions[0].pk),
        str(questions[1].pk),
    ]
    response = organizer_client.post(
        control_url(event, 'control:event.products.questions.reorder'),
        data={'ids': attendee_ids},
        content_type='application/json',
    )
    assert response.status_code == 200

    event.settings.flush()
    saved_order = event.settings.system_question_order
    assert saved_order['street'] == 0
    assert saved_order['zipcode'] == 0
    assert saved_order['city'] == 0
    assert saved_order['country'] == 0
    assert saved_order['order_email'] == 2

    with scope(organizer=event.organizer, event=event):
        cartpos.product.questions_to_ask = list(event.questions.order_by('position'))
        cartpos.answerlist = []
        form = BaseQuestionsForm(event=event, cartpos=cartpos)
    field_names = list(form.fields.keys())
    assert field_names == [
        'street',
        'zipcode',
        'city',
        'country',
        'state',
        'attendee_name_parts',
        f'question_{questions[0].pk}',
        f'question_{questions[1].pk}',
    ]


@pytest.mark.django_db
def test_base_questions_form_uses_street_position_when_address_subfields_missing(event, questions):
    event.settings.attendee_names_asked = False
    event.settings.attendee_addresses_asked = True
    event.settings.system_question_order = {'street': 0}
    with scope(organizer=event.organizer, event=event):
        product = Product.objects.create(event=event, name='Ticket', default_price=10, admission=True)
        for idx, q in enumerate(questions, start=1):
            q.position = idx
            q.save(update_fields=['position'])
            q.products.add(product)
        cartpos = CartPosition.objects.create(
            event=event,
            product=product,
            price=10,
            cart_id='cart-addr-fallback',
            country='US',
            expires=now() + timedelta(hours=1),
        )
        cartpos.product.questions_to_ask = list(questions)
        cartpos.answerlist = []
        form = BaseQuestionsForm(event=event, cartpos=cartpos)

    field_names = list(form.fields.keys())
    assert field_names == [
        'street',
        'zipcode',
        'city',
        'country',
        'state',
        f'question_{questions[0].pk}',
        f'question_{questions[1].pk}',
    ]


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_explicit_address_component_positions_are_respected(organizer_client, event, questions):
    response = organizer_client.post(
        control_url(event, 'control:event.products.questions.reorder'),
        data={'ids': ['street', 'city', 'zipcode', 'country', str(questions[0].pk), str(questions[1].pk)]},
        content_type='application/json',
    )
    assert response.status_code == 200

    event.settings.flush()
    saved_order = event.settings.system_question_order
    assert saved_order['street'] == 0
    assert saved_order['city'] == 1
    assert saved_order['zipcode'] == 2
    assert saved_order['country'] == 3


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_reorder_questions_locks_event_and_flushes_stale_settings_cache(
    organizer_client, event, questions, monkeypatch
):
    event.settings.system_question_order = {'order_email': 99}
    # Populate stale cache in memory/backend, then update DB directly behind the cache.
    _ = event.settings.system_question_order
    Event_SettingsStore.objects.filter(object=event, key='system_question_order').update(
        value=json.dumps({'order_email': 0, 'order_phone': 2, 'name_address': 1})
    )

    select_for_update_calls = []
    original_select_for_update = Event.objects.select_for_update

    def tracked_select_for_update(*args, **kwargs):
        select_for_update_calls.append(kwargs)
        return original_select_for_update(*args, **kwargs)

    monkeypatch.setattr(Event.objects, 'select_for_update', tracked_select_for_update)

    response = organizer_client.post(
        control_url(event, 'control:event.products.questions.reorder'),
        data={
            'ids': [
                'attendee_name_parts',
                'attendee_email',
                'company',
                'job_title',
                'street',
                str(questions[0].pk),
                str(questions[1].pk),
            ]
        },
        content_type='application/json',
    )
    assert response.status_code == 200
    assert select_for_update_calls == [{'no_key': True}]

    event.settings.flush()
    saved_order = event.settings.system_question_order
    assert saved_order['order_email'] == 0
    assert saved_order['order_phone'] == 2
    assert saved_order['name_address'] == 1
    assert saved_order['street'] == 4
