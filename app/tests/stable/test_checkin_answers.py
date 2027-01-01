from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from django.utils.timezone import now
from django_scopes import scope

from eventyay.base.models import Order, OrderPosition
from eventyay.base.services.checkin import _save_answers, perform_checkin


@pytest.mark.parametrize('empty', ['', None, []])
def test_clear_answer_does_not_save_deleted_row(empty):
    position = SimpleNamespace(_prefetched_objects_cache={'answers': []})
    previous = Mock()

    _save_answers(position, {1: previous}, {1: empty})

    previous.delete.assert_called_once_with()
    previous.save.assert_not_called()
    previous.options.add.assert_not_called()
    assert 'answers' not in position._prefetched_objects_cache


def test_clearing_one_answer_still_updates_the_next():
    first, second = Mock(), Mock()

    _save_answers(SimpleNamespace(), {1: first, 2: second}, {1: None, 2: 'Updated'})

    first.delete.assert_called_once_with()
    assert second.answer == 'Updated'
    second.save.assert_called_once_with()


def test_clear_saved_checkin_answer(event, organizer):
    with scope(event=event, organizer=organizer):
        checkin_list = event.checkin_lists.create(name='Gate', all_products=True)
        product = event.products.create(name='Ticket', default_price=3, admission=True)
        order = Order.objects.create(
            event=event,
            code='GATE1',
            status=Order.STATUS_PAID,
            datetime=now(),
            expires=now() + timedelta(days=1),
            total=3,
        )
        position = OrderPosition.objects.create(order=order, product=product, price=3, positionid=1)
        question = event.questions.create(question='Meal', type='S', required=False, ask_during_checkin=True)
        question.products.add(product)
        position.answers.create(question=question, answer='Vegan')

        perform_checkin(position, checkin_list, {question: question.clean_answer('')}, questions_supported=True)

        assert not position.answers.filter(question=question).exists()
