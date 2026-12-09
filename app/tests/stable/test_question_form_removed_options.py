"""
Regression tests for #8146: the Internal identifier and Hidden field options are no longer part of
the order form (custom field) configuration, while existing identifiers and hidden flags keep working.
"""

from datetime import timedelta
from decimal import Decimal

import pytest
from bs4 import BeautifulSoup
from django.test import override_settings
from django.utils import timezone
from django_scopes import scope

from eventyay.base.models import Order, OrderPosition, Product, Question, QuestionAnswer
from tests.tickets.base import extract_form_fields


pytestmark = [
    pytest.mark.django_db,
    pytest.mark.usefixtures('allow_all_entitlements'),
]


@pytest.fixture
def product(event):
    with scope(organizer=event.organizer, event=event):
        return Product.objects.create(event=event, name='Ticket', default_price=10, admission=True)


def add_url(event):
    return f'/control/event/{event.organizer.slug}/{event.slug}/questions/add'


def edit_url(event, question):
    return f'/control/event/{event.organizer.slug}/{event.slug}/questions/{question.pk}/change'


def get_form(client, url):
    response = client.get(url)
    assert response.status_code == 200
    doc = BeautifulSoup(response.content.decode(), 'lxml')
    form = doc.find(attrs={'name': 'question_0'}).find_parent('form')
    return form


@override_settings(SITE_URL='https://testserver')
def test_question_form_does_not_offer_identifier_or_hidden(organizer_client, event, product):
    form = get_form(organizer_client, add_url(event))

    assert form.find(attrs={'name': 'identifier'}) is None
    assert form.find(attrs={'name': 'hidden'}) is None
    assert 'make it easier to match the data with other sources' not in str(form)
    assert 'invisible to customers in the public ticket shop' not in str(form)

    # The remaining configuration options are unchanged.
    for name in (
        'question_0',
        'help_text_0',
        'type',
        'required',
        'ask_during_checkin',
        'print_on_invoice',
        'products',
        'dependency_question',
    ):
        assert form.find(attrs={'name': name}) is not None, name


@override_settings(SITE_URL='https://testserver')
def test_creating_question_generates_identifier(organizer_client, event, product):
    data = extract_form_fields(get_form(organizer_client, add_url(event)))
    data.update({'question_0': 'What is your shoe size?', 'type': Question.TYPE_NUMBER, 'products': product.pk})

    response = organizer_client.post(add_url(event), data)
    assert response.status_code == 302

    with scope(organizer=event.organizer, event=event):
        question = Question.objects.get(event=event)
        assert str(question.question) == 'What is your shoe size?'
        assert len(question.identifier) == 8
        assert question.hidden is False


@override_settings(SITE_URL='https://testserver')
def test_editing_question_keeps_existing_identifier_and_hidden_flag(organizer_client, event, product):
    with scope(organizer=event.organizer, event=event):
        question = Question.objects.create(
            event=event, question='Seat', type=Question.TYPE_STRING, identifier='SEATNO', hidden=True
        )
        question.products.add(product)

    data = extract_form_fields(get_form(organizer_client, edit_url(event, question)))
    data.update(
        {
            'question_0': 'Internal seat',
            # Values for the removed options must be ignored, even if they are posted.
            'identifier': 'CHANGED',
        }
    )
    data.pop('hidden', None)

    response = organizer_client.post(edit_url(event, question), data)
    assert response.status_code == 302

    question.refresh_from_db()
    assert str(question.question) == 'Internal seat'
    assert question.identifier == 'SEATNO'
    assert question.hidden is True


@override_settings(SITE_URL='https://testserver')
def test_posting_hidden_cannot_hide_question(organizer_client, event, product):
    with scope(organizer=event.organizer, event=event):
        question = Question.objects.create(event=event, question='Company', type=Question.TYPE_STRING)
        question.products.add(product)

    data = extract_form_fields(get_form(organizer_client, edit_url(event, question)))
    data['hidden'] = 'on'

    response = organizer_client.post(edit_url(event, question), data)
    assert response.status_code == 302

    question.refresh_from_db()
    assert question.hidden is False


def test_previously_hidden_question_stays_hidden_from_attendees(event, product):
    with scope(organizer=event.organizer, event=event):
        visible = Question.objects.create(event=event, question='Company', type=Question.TYPE_STRING)
        hidden = Question.objects.create(event=event, question='VIP', type=Question.TYPE_STRING, hidden=True)
        visible.products.add(product)
        hidden.products.add(product)
        order = Order.objects.create(
            event=event,
            code='HIDDN',
            email='buyer@example.org',
            status=Order.STATUS_PAID,
            datetime=timezone.now(),
            expires=timezone.now() + timedelta(days=1),
            total=Decimal('10'),
            locale='en',
        )
        position = OrderPosition.objects.create(order=order, product=product, price=Decimal('10'))
        QuestionAnswer.objects.create(orderposition=position, question=visible, answer='ACME')
        QuestionAnswer.objects.create(orderposition=position, question=hidden, answer='yes')

        # Attendee-facing views use all=False.
        position.cache_answers(all=False)
        assert [q.pk for q in position.questions] == [visible.pk]

        # Staff (control panel) still see and keep the answer to the hidden question.
        position.cache_answers(all=True)
        assert {q.pk for q in position.questions} == {visible.pk, hidden.pk}
        assert QuestionAnswer.objects.filter(question=hidden, answer='yes').exists()


@pytest.fixture
def token_client(team):
    from rest_framework.test import APIClient

    api_client = APIClient()
    token = team.tokens.create(name='Question API Token')
    api_client.credentials(HTTP_AUTHORIZATION='Token ' + token.token)
    return api_client


def test_api_still_accepts_and_returns_identifier_and_hidden(token_client, organizer, event, product):
    url = f'/api/v1/organizers/{organizer.slug}/events/{event.slug}/questions/'
    response = token_client.post(
        url,
        {
            'question': {'en': 'Badge colour'},
            'type': Question.TYPE_STRING,
            'products': [product.pk],
            'identifier': 'BADGE',
            'hidden': True,
        },
        format='json',
    )
    assert response.status_code == 201, response.content
    assert response.data['identifier'] == 'BADGE'
    assert response.data['hidden'] is True

    response = token_client.get(f'{url}{response.data["id"]}/')
    assert response.status_code == 200
    assert response.data['identifier'] == 'BADGE'
    assert response.data['hidden'] is True
