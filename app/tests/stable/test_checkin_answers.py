from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from eventyay.base.services.checkin import _save_answers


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
