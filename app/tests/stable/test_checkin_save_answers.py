from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import (
    Event,
    Order,
    OrderPosition,
    Organizer,
    Product,
    Question,
    QuestionOption,
)
from eventyay.base.services.checkin import perform_checkin


@pytest.fixture
def checkin_setup():
    organizer = Organizer.objects.create(name='Dummy', slug='dummy-sa')
    event = Event.objects.create(
        organizer=organizer,
        name='Dummy',
        slug='dummy-sa',
        date_from=now() + timedelta(days=1),
        date_to=now() + timedelta(days=1, hours=3),
    )
    event.settings.timezone = 'Europe/Berlin'
    with scope(event=event, organizer=organizer):
        product = Product.objects.create(
            event=event, name='Ticket', default_price=Decimal('10.00')
        )
        clist = event.checkin_lists.create(name='Default', all_products=True)
        order = Order.objects.create(
            code='SAVE1',
            event=event,
            email='attendee@example.com',
            status=Order.STATUS_PAID,
            datetime=now(),
            expires=now() + timedelta(days=1),
            total=Decimal('10.00'),
        )
        position = OrderPosition.objects.create(
            order=order, product=product, price=Decimal('10.00')
        )
        yield event, clist, position


@pytest.mark.django_db
@pytest.mark.parametrize('cleared_value', ['', None])
def test_clearing_text_answer_deletes_without_resaving(checkin_setup, cleared_value):
    event, clist, position = checkin_setup
    question = Question.objects.create(
        event=event,
        question='Dietary note',
        type=Question.TYPE_STRING,
        ask_during_checkin=True,
        required=False,
    )
    question.products.add(position.product)
    position.answers.create(question=question, answer='Vegan')

    perform_checkin(position, clist, {question: cleared_value}, questions_supported=True, force=True)

    assert not position.answers.filter(question=question).exists()


@pytest.mark.django_db
def test_clearing_multiple_choice_answer_deletes_without_resaving(checkin_setup):
    event, clist, position = checkin_setup
    question = Question.objects.create(
        event=event,
        question='Workshops',
        type=Question.TYPE_CHOICE_MULTIPLE,
        ask_during_checkin=True,
        required=False,
    )
    question.products.add(position.product)
    option = QuestionOption.objects.create(question=question, answer='Morning')
    qa = position.answers.create(question=question, answer='Morning')
    qa.options.add(option)

    perform_checkin(position, clist, {question: []}, questions_supported=True, force=True)

    assert not position.answers.filter(question=question).exists()
