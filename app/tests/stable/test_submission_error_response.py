from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from eventyay.api.views.submission import SubmissionViewSet
from eventyay.common.exceptions import SubmissionError


@pytest.mark.parametrize('action', ['accept', 'reject', 'confirm', 'cancel', 'make_submitted'])
def test_submission_status_update_keeps_unexpected_error_internal(action, monkeypatch):
    view = SubmissionViewSet()
    submission = Mock()
    getattr(submission, action).side_effect = RuntimeError('internal database detail')
    monkeypatch.setattr(view, 'get_object', lambda: submission)

    response = getattr(view, action)(SimpleNamespace(user=object()))

    assert response.status_code == 500
    assert response.data == {'detail': 'Could not update submission status.'}


def test_submission_status_update_reports_expected_validation_error(monkeypatch):
    view = SubmissionViewSet()
    submission = Mock()
    submission.accept.side_effect = SubmissionError('Invalid submission status.')
    monkeypatch.setattr(view, 'get_object', lambda: submission)

    response = view.accept(SimpleNamespace(user=object()))

    assert response.status_code == 400
    assert response.data == {'detail': 'Invalid submission status.'}
