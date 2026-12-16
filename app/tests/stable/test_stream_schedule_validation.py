from unittest.mock import Mock, patch

import pytest
from django.core.exceptions import ValidationError
from django.utils.translation import override

from eventyay.api.views.stream_schedule import StreamScheduleViewSet


@pytest.mark.parametrize('action', ['create', 'update'])
@pytest.mark.parametrize(
    ('errors', 'expected'),
    [
        ({'title': ['Required.']}, {'title': ['Required.']}),
        (['Invalid time.'], {'__all__': ['Invalid time.']}),
        ([], {'__all__': ['Invalid stream schedule.']}),
    ],
)
def test_stream_schedule_save_validation(rf, action, errors, expected):
    view = StreamScheduleViewSet()
    view.get_room = Mock()
    view.get_object = Mock()
    serializer = Mock(context={})
    serializer.save.side_effect = ValidationError(errors)
    view.get_serializer = Mock(return_value=serializer)
    request = rf.post('/')
    request.data = {}

    with override('en'), patch('eventyay.api.views.stream_schedule.transaction.atomic'):
        response = getattr(view, action)(request)

    assert response.status_code == 400
    assert response.data == expected
