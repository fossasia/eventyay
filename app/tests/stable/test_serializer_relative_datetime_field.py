import datetime
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError

from eventyay.base.reldate import RelativeDateWrapper, SerializerRelativeDateTimeField


def test_serializer_relative_datetime_field_accepts_none():
    field = SerializerRelativeDateTimeField()
    assert field.to_internal_value(None) is None


def test_serializer_relative_datetime_field_parses_valid_values():
    field = SerializerRelativeDateTimeField()
    parsed = field.to_internal_value('RELDATE/2/10:30:00/date_from/')
    assert isinstance(parsed, RelativeDateWrapper)
    assert parsed.data.days_before == 2
    assert parsed.data.time == datetime.time(10, 30, 0)
    assert parsed.data.base_date_name == 'date_from'


@pytest.mark.parametrize(
    'invalid_value',
    [
        'not-a-date',
        'RELDATE/1',
        'RELDATE/2/-/invalid_base/',
        'RELDATE/minutes/abc/date_from/',
        'RELDATE/2/99:00:00/date_from/',
        12345,
        ['RELDATE/1/-/date_from/'],
    ],
)
def test_serializer_relative_datetime_field_rejects_invalid_values(invalid_value):
    field = SerializerRelativeDateTimeField()
    with pytest.raises(ValidationError, match='Invalid relative date'):
        field.to_internal_value(invalid_value)


def test_serializer_relative_datetime_field_does_not_swallow_unexpected_errors():
    field = SerializerRelativeDateTimeField()
    with patch.object(RelativeDateWrapper, 'from_string', side_effect=RuntimeError('boom')):
        with pytest.raises(RuntimeError, match='boom'):
            field.to_internal_value('RELDATE/1/-/date_from/')
