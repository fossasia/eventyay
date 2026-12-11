import copy
from datetime import timedelta
from decimal import Decimal
from unittest import mock

import pytest
from django.utils.timezone import now
from django_scopes import scope

from eventyay.api.serializers.cart import CartPositionCreateSerializer, CartPositionSerializer
from eventyay.api.views.cart import CartPositionViewSet
from eventyay.base.models import Question, SeatingPlan
from eventyay.base.models.orders import CartPosition


pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures('allow_all_entitlements')]

CARTPOS_CREATE_PAYLOAD = {
    'cart_id': 'aaa@api',
    'product': 1,
    'variation': None,
    'price': '23.00',
    'attendee_name_parts': {'full_name': 'Peter'},
    'attendee_email': None,
    'addon_to': None,
    'subevent': None,
    'expires': '2018-06-11T10:00:00Z',
    'includes_tax': True,
    'sales_channel': 'web',
    'answers': [],
}


@pytest.fixture
def token_client(team):
    """Return an API client authenticated with a team token."""
    from rest_framework.test import APIClient

    api_client = APIClient()
    token = team.tokens.create(name='Cart API Token')
    api_client.credentials(HTTP_AUTHORIZATION='Token ' + token.token)
    return api_client


@pytest.fixture
def item(event):
    """Provide a primary product for the test event."""
    with scope(organizer=event.organizer, event=event):
        return event.products.create(name='Budget Ticket', default_price=23)


@pytest.fixture
def quota(event, item):
    """Provide a quota assigned to the main test product."""
    with scope(organizer=event.organizer, event=event):
        q = event.quotas.create(name='Budget Quota', size=200)
        q.products.add(item)
        return q


@pytest.fixture
def question(event, item):
    """Provide a question with an option linked to the main test product."""
    with scope(organizer=event.organizer, event=event):
        q = event.questions.create(question='T-Shirt size', type='S', identifier='ABC')
        q.products.add(item)
        q.options.create(answer='XL', identifier='LVETRWVU')
        return q


@pytest.fixture
def seat(event, organizer, item):
    """Provide a seating plan and seat mapping for testing seat allocation."""
    with scope(organizer=organizer, event=event):
        SeatingPlan.objects.create(name='Plan', organizer=organizer, layout='{}')
        event.seat_category_mappings.create(layout_category='Stalls', product=item)
        return event.seats.create(seat_number='A1', product=item, seat_guid='A1')


def test_cartpos_create_omitted_sales_channel(token_client, organizer, event, item, quota, seat):
    """Test that an omitted sales channel defaults to web for seat availability."""
    with scope(organizer=organizer, event=event):
        seat.blocked = True
        seat.save()
        event.settings.seating_allow_blocked_seats_for_channel = ['web']
    res = copy.deepcopy(CARTPOS_CREATE_PAYLOAD)
    res['product'] = item.pk
    res['seat'] = seat.seat_guid
    del res['sales_channel']
    resp = token_client.post(
        f'/api/v1/organizers/{organizer.slug}/events/{event.slug}/cartpositions/',
        format='json',
        data=res,
    )
    assert resp.status_code == 201


def test_cartpos_create_omitted_answers(token_client, organizer, event, item, quota):
    """Test cart position creation when answers field is completely omitted from payload."""
    res = copy.deepcopy(CARTPOS_CREATE_PAYLOAD)
    res['product'] = item.pk
    del res['answers']
    resp = token_client.post(
        f'/api/v1/organizers/{organizer.slug}/events/{event.slug}/cartpositions/',
        format='json',
        data=res,
    )
    assert resp.status_code == 201
    with scope(organizer=organizer, event=event):
        cp = CartPosition.objects.get(pk=resp.data['id'])
        assert cp.product == item
        assert cp.answers.count() == 0


def test_cartpos_create_text_answer_without_options(token_client, organizer, event, item, quota, question):
    """Test cart position creation when answering non-choice question without options field."""
    res = copy.deepcopy(CARTPOS_CREATE_PAYLOAD)
    res['product'] = item.pk
    res['answers'] = [{'question': question.pk, 'answer': 'Custom Answer'}]
    resp = token_client.post(
        f'/api/v1/organizers/{organizer.slug}/events/{event.slug}/cartpositions/',
        format='json',
        data=res,
    )
    assert resp.status_code == 201
    with scope(organizer=organizer, event=event):
        cp = CartPosition.objects.get(pk=resp.data['id'])
        answ = cp.answers.first()
        assert answ.question == question
        assert answ.answer == 'Custom Answer'


def test_cartpos_create_serializer_choice_answer_without_answer(event, item, quota, question):
    """Test that serializer create handles choice-question answers omitting answer field."""
    with scope(organizer=event.organizer, event=event):
        question.type = Question.TYPE_CHOICE
        question.save()
        opt = question.options.first()
        serializer = CartPositionCreateSerializer(context={'event': event})
        validated_data = {
            'product': item,
            'price': Decimal('23.00'),
            'answers': [{'question': question, 'options': [opt]}],
        }
        cp = serializer.create(validated_data)
        answ = cp.answers.first()
        assert answ.question == question
        assert answ.answer == ''
        assert answ.options.first() == opt


def test_cartpos_create_choice_answer_without_answer(token_client, organizer, event, item, quota, question):
    """Test cart position creation when answering choice question omitting answer field via HTTP POST."""
    with scope(organizer=organizer, event=event):
        question.type = Question.TYPE_CHOICE
        question.save()
        opt = question.options.first()
    res = copy.deepcopy(CARTPOS_CREATE_PAYLOAD)
    res['product'] = item.pk
    res['answers'] = [{'question': question.pk, 'options': [opt.pk]}]
    resp = token_client.post(
        f'/api/v1/organizers/{organizer.slug}/events/{event.slug}/cartpositions/',
        format='json',
        data=res,
    )
    assert resp.status_code == 201
    with scope(organizer=organizer, event=event):
        cp = CartPosition.objects.get(pk=resp.data['id'])
        answ = cp.answers.first()
        assert answ.question == question
        assert answ.options.first() == opt


def test_cartpos_create_text_answer_with_null_answer(token_client, organizer, event, item, quota, question):
    """Test that a null text answer is accepted and stored as an empty answer."""
    res = copy.deepcopy(CARTPOS_CREATE_PAYLOAD)
    res['product'] = item.pk
    res['answers'] = [{'question': question.pk, 'answer': None, 'options': []}]
    resp = token_client.post(
        f'/api/v1/organizers/{organizer.slug}/events/{event.slug}/cartpositions/',
        format='json',
        data=res,
    )
    assert resp.status_code == 201

    with scope(organizer=organizer, event=event):
        answ = CartPosition.objects.get(pk=resp.data['id']).answers.first()
        assert answ.answer == ''


def test_cartpos_create_serializer_text_answer_without_answer(event, item, quota, question):
    """Test that serializer create handles non-choice answers omitting answer field."""
    with scope(organizer=event.organizer, event=event):
        serializer = CartPositionCreateSerializer(context={'event': event})
        validated_data = {
            'product': item,
            'price': Decimal('23.00'),
            'answers': [{'question': question, 'options': []}],
        }
        cp = serializer.create(validated_data)
        answ = cp.answers.first()
        assert answ.question == question
        assert answ.answer == ''


def test_cartpos_create_serializer_handles_null_answers(event, item, quota):
    """Test that a null answer collection is treated as no answers."""
    with scope(organizer=event.organizer, event=event):
        serializer = CartPositionCreateSerializer(context={'event': event})
        validated_data = {
            'product': item,
            'price': Decimal('23.00'),
            'answers': None,
        }
        cp = serializer.create(validated_data)
        assert cp.answers.count() == 0


def test_cartpos_viewset_queryset_prefetch(event, item, question, django_assert_num_queries):
    """Test that cart position serialization prefetches nested answer data without N+1 queries."""
    with scope(organizer=event.organizer, event=event):
        question.type = Question.TYPE_CHOICE
        question.save()
        opt = question.options.first()
        for i in range(2):
            cp = CartPosition.objects.create(
                event=event,
                product=item,
                price=Decimal('23.00'),
                expires=now() + timedelta(minutes=30),
                cart_id=f'test{i}@api',
            )
            ans = cp.answers.create(question=question, answer='Opt')
            ans.options.add(opt)

    request = mock.MagicMock()
    request.event = event
    view = CartPositionViewSet()
    view.request = request

    with scope(organizer=event.organizer, event=event):
        qs = view.get_queryset()
        with django_assert_num_queries(4):
            data = CartPositionSerializer(qs, many=True, context={'event': event}).data

    assert len(data) == 2
    assert all(position['answers'] for position in data)
    assert all(position['answers'][0]['options'] == [opt.pk] for position in data)
