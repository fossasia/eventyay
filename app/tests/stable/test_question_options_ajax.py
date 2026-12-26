import ast
import inspect

import pytest
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import Question
from eventyay.control.views import product as product_views


@pytest.mark.django_db
def test_question_options_ajax_is_unique_and_returns_options(organizer_client, event, settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'

    module = ast.parse(inspect.getsource(product_views))
    definitions = [
        node
        for node in module.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == 'question_options_ajax'
    ]
    assert len(definitions) == 1
    assert callable(product_views.question_options_ajax)

    with scope(event=event, organizer=event.organizer):
        question = event.questions.create(question='Ticket type', type=Question.TYPE_CHOICE)
        question.options.create(answer='General', identifier='general')

    response = organizer_client.get(
        reverse(
            'control:event.products.questions.options',
            kwargs={
                'organizer': event.organizer.slug,
                'event': event.slug,
                'question': question.pk,
            },
        ),
        secure=True,
    )

    assert response.status_code == 200
    assert response.json() == {
        'type': Question.TYPE_CHOICE,
        'options': [{'identifier': 'general', 'answer': 'General'}],
    }

    response = organizer_client.get(
        reverse(
            'control:event.products.questions.options',
            kwargs={
                'organizer': event.organizer.slug,
                'event': event.slug,
                'question': question.pk + 999999,
            },
        ),
        secure=True,
    )

    assert response.status_code == 404
    assert response.json() == {'error': 'Question not found'}


@pytest.mark.django_db
def test_question_options_ajax_requires_change_items(organizer_client, event, team, settings):
    settings.SITE_URL = 'https://testserver'
    settings.SITE_NETLOC = 'testserver'

    with scope(event=event, organizer=event.organizer):
        question = event.questions.create(question='Ticket type', type=Question.TYPE_CHOICE)

    team.can_change_items = False
    team.save(update_fields=['can_change_items'])

    response = organizer_client.get(
        reverse(
            'control:event.products.questions.options',
            kwargs={
                'organizer': event.organizer.slug,
                'event': event.slug,
                'question': question.pk,
            },
        ),
        secure=True,
    )

    assert response.status_code == 403
