import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django_scopes import scope
from rest_framework.test import APIClient

from eventyay.base.models import Product, Question, QuestionOption


@pytest.mark.django_db
def test_ticket_question_list_batches_products(event, team, allow_all_entitlements):
    with scope(event=event, organizer=event.organizer):
        workshops = event.categories.create(name='Workshops', position=2)
        tickets = event.categories.create(name='Tickets', position=1)
        workshop = event.products.create(name='Workshop', category=workshops, position=0, default_price=5)
        standard = event.products.create(name='Standard', category=tickets, position=2, default_price=10)
        early = event.products.create(name='Early bird', category=tickets, position=1, default_price=8)

        empty = event.questions.create(question='Company', type=Question.TYPE_STRING, position=2)
        meal = event.questions.create(question='Meal', type=Question.TYPE_CHOICE, position=1)
        meal.products.add(workshop, standard, early)
        option = meal.options.create(answer='Vegetarian')

    client = APIClient()
    token = team.tokens.create(name='Ticket questions')
    client.credentials(HTTP_AUTHORIZATION='Token ' + token.token)
    url = f'/api/v1/organizers/{event.organizer.slug}/events/{event.slug}/questions/'
    with CaptureQueriesContext(connection) as queries:
        response = client.get(url)

    assert response.status_code == 200
    results = response.data['results']
    assert [row['id'] for row in results] == [meal.pk, empty.pk]
    assert results[0]['products'] == [early.pk, standard.pk, workshop.pk]
    assert [row['id'] for row in results[0]['options']] == [option.pk]
    assert results[1]['products'] == []
    assert results[1]['options'] == []
    for model in (Product, QuestionOption):
        assert sum(f'FROM "{model._meta.db_table}"' in query['sql'] for query in queries) == 1, model.__name__
