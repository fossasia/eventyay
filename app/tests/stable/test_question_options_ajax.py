"""Regression tests for the control panel endpoint that returns the options of a question."""

import ast
import inspect
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django_scopes import scope

from eventyay.base.models import Question, QuestionOption, Team
from eventyay.control.views import product


User = get_user_model()


def _options_url(question):
    return reverse(
        'control:event.products.questions.options',
        kwargs={
            'organizer': question.event.organizer.slug,
            'event': question.event.slug,
            'question': question.pk,
        },
    )


def test_question_options_view_is_defined_only_once():
    source = Path(inspect.getsourcefile(product)).read_text(encoding='utf-8')
    definitions = [
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name == 'question_options_ajax'
    ]

    assert len(definitions) == 1, (
        'question_options_ajax is defined more than once; only the last definition is reachable through '
        'control:event.products.questions.options'
    )


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_returns_options_of_a_choice_question(organizer_client, event):
    with scope(organizer=event.organizer, event=event):
        question = Question.objects.create(event=event, question='T-shirt size', type=Question.TYPE_CHOICE)
        QuestionOption.objects.create(question=question, answer='Small', identifier='S')
        QuestionOption.objects.create(question=question, answer='Large', identifier='L')

    response = organizer_client.get(_options_url(question))

    assert response.status_code == 200
    payload = response.json()
    assert payload['type'] == Question.TYPE_CHOICE
    assert sorted(payload['options'], key=lambda option: option['identifier']) == [
        {'identifier': 'L', 'answer': 'Large'},
        {'identifier': 'S', 'answer': 'Small'},
    ]


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_returns_yes_and_no_for_a_boolean_question(organizer_client, event):
    with scope(organizer=event.organizer, event=event):
        question = Question.objects.create(event=event, question='Vegetarian?', type=Question.TYPE_BOOLEAN)

    response = organizer_client.get(_options_url(question))

    assert response.status_code == 200
    payload = response.json()
    assert payload['type'] == Question.TYPE_BOOLEAN
    assert [option['identifier'] for option in payload['options']] == ['True', 'False']


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_unknown_question_returns_404(organizer_client, event):
    url = reverse(
        'control:event.products.questions.options',
        kwargs={'organizer': event.organizer.slug, 'event': event.slug, 'question': 123456},
    )

    response = organizer_client.get(url)

    assert response.status_code == 404
    assert response.json() == {'error': 'Question not found'}


@pytest.mark.django_db
@override_settings(SITE_URL='https://testserver')
def test_user_without_can_change_items_is_rejected(event, organizer, client):
    viewer = User.objects.create_user(
        email='viewer@example.com',
        password='viewerpass123',
        fullname='Viewer',
        locale='en',
    )
    team = Team.objects.create(organizer=organizer, name='Order viewers', all_events=True, can_view_orders=True)
    team.members.add(viewer)
    with scope(organizer=event.organizer, event=event):
        question = Question.objects.create(event=event, question='T-shirt size', type=Question.TYPE_CHOICE)
    client.force_login(viewer)

    response = client.get(_options_url(question))

    assert response.status_code == 403
