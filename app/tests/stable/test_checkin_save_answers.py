from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Event, Order, OrderPosition, Organizer, Question
from eventyay.base.services.checkin import perform_checkin


@pytest.fixture
def event():
    organizer = Organizer.objects.create(name='Dummy', slug='dummy-checkin-answers')
    event = Event.objects.create(
        organizer=organizer,
        name='Dummy',
        slug='dummy-checkin-answers',
        date_from=now(),
        plugins='eventyay.plugins.banktransfer',
    )
    event.settings.timezone = 'Europe/Berlin'
    with scope(event=event, organizer=organizer):
        yield event


@pytest.fixture
def clist(event):
    return event.checkin_lists.create(name='Default', all_products=True)


@pytest.fixture
def item(event):
    return event.products.create(name='Ticket', default_price=Decimal('3.00'), admission=True)


@pytest.fixture
def position(event, item):
    order = Order.objects.create(
        code='CLR01',
        event=event,
        email='dummy@dummy.test',
        status=Order.STATUS_PAID,
        locale='en',
        datetime=now() - timedelta(days=1),
        expires=now() + timedelta(days=10),
        total=Decimal('23.00'),
    )
    return OrderPosition.objects.create(
        order=order,
        product=item,
        variation=None,
        price=Decimal('23.00'),
        attendee_name_parts={'full_name': 'Peter'},
        positionid=1,
    )


@pytest.mark.django_db
@pytest.mark.parametrize('cleared_value', ['', None])
def test_perform_checkin_deletes_cleared_text_answer(event, position, clist, cleared_value):
    question = event.questions.create(
        question='Dietary notes?',
        type=Question.TYPE_STRING,
        required=False,
        ask_during_checkin=True,
    )
    question.products.add(position.product)
    position.answers.create(question=question, answer='Vegan')

    perform_checkin(position, clist, {question: cleared_value}, questions_supported=True, force=True)

    assert not position.answers.filter(question=question).exists()


@pytest.mark.django_db
def test_perform_checkin_deletes_cleared_multi_choice_answer(event, position, clist):
    question = event.questions.create(
        question='Tags?',
        type=Question.TYPE_CHOICE_MULTIPLE,
        required=False,
        ask_during_checkin=True,
    )
    question.products.add(position.product)
    option = question.options.create(answer='VIP', identifier='VIP')
    answer = position.answers.create(question=question, answer='VIP')
    answer.options.add(option)

    perform_checkin(position, clist, {question: []}, questions_supported=True, force=True)

    assert not position.answers.filter(question=question).exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ('qtype', 'initial', 'updated', 'expected'),
    [
        (Question.TYPE_NUMBER, '5', Decimal('0'), '0'),
        (Question.TYPE_BOOLEAN, 'True', False, 'False'),
    ],
)
def test_perform_checkin_preserves_valid_falsey_answers(
    event, position, clist, qtype, initial, updated, expected
):
    question = event.questions.create(
        question='Count or flag?',
        type=qtype,
        required=False,
        ask_during_checkin=True,
    )
    question.products.add(position.product)
    position.answers.create(question=question, answer=initial)

    perform_checkin(position, clist, {question: updated}, questions_supported=True, force=True)

    stored = position.answers.get(question=question)
    assert stored.answer == expected
