"""Verify that the Talk API schema docs match SubmitterAccessCodeSerializer (#7917)."""

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from django.http import QueryDict
from django_scopes import scope

from eventyay.api.serializers.access_code import SubmitterAccessCodeSerializer
from eventyay.api.serializers.submission import SubmissionTypeSerializer, TrackSerializer
from eventyay.base.models import SubmissionType, Track


SCHEMA_PATH = Path(__file__).resolve().parents[3] / 'doc' / 'api-reference' / 'talk-schema.yml'
LEGACY_ALIASES = {'track', 'submission_type'}
PLURAL_FIELDS = {'tracks', 'submission_types'}
EXPANDED_SCHEMA_REFS = {
    'tracks': ('Track', TrackSerializer),
    'submission_types': ('SubmissionType', SubmissionTypeSerializer),
}
ACCESS_CODE_PATHS = (
    '/api/events/{event}/access-codes/',
    '/api/events/{event}/access-codes/{id}/',
)


@pytest.fixture(scope='module')
def schema():
    if not SCHEMA_PATH.exists():
        pytest.skip(f'{SCHEMA_PATH} is not available in this environment')
    with SCHEMA_PATH.open(encoding='utf-8') as schema_file:
        return yaml.safe_load(schema_file)


def test_response_schema_matches_serializer_fields_and_legacy_aliases(schema):
    schemas = schema['components']['schemas']
    properties = schemas['SubmitterAccessCode']['properties']

    assert set(properties) == set(SubmitterAccessCodeSerializer.Meta.fields) | LEGACY_ALIASES
    for field_name, (ref_name, nested_serializer) in EXPANDED_SCHEMA_REFS.items():
        items = properties[field_name]['items']
        assert properties[field_name]['type'] == 'array'
        assert items == {
            'oneOf': [
                {'type': 'integer'},
                {'$ref': f'#/components/schemas/{ref_name}'},
            ]
        }
        assert set(schemas[ref_name]['properties']) == set(nested_serializer.Meta.fields)

    for name in LEGACY_ALIASES:
        assert properties[name]['type'] == 'integer'
        assert properties[name]['deprecated'] is True
        assert properties[name]['nullable'] is True


def test_request_schema_matches_writable_fields_and_legacy_aliases(schema):
    properties = schema['components']['schemas']['SubmitterAccessCodeRequest']['properties']
    writable = {name for name, field in SubmitterAccessCodeSerializer().fields.items() if not field.read_only}

    assert set(properties) == writable | LEGACY_ALIASES
    for name in PLURAL_FIELDS:
        assert properties[name]['type'] == 'array'
        assert properties[name]['items'] == {'type': 'integer'}
    for name in LEGACY_ALIASES:
        assert properties[name]['type'] == 'integer'
        assert properties[name]['deprecated'] is True
        assert properties[name]['nullable'] is True


@pytest.mark.parametrize('path', ACCESS_CODE_PATHS)
def test_expand_parameter_uses_plural_expandable_fields(schema, path):
    parameters = schema['paths'][path]['get']['parameters']
    expand = next(param for param in parameters if param['name'] == 'expand')
    enum_values = set(expand['schema']['items']['enum'])

    assert enum_values == set(SubmitterAccessCodeSerializer.Meta.expandable_fields)
    assert enum_values.isdisjoint(LEGACY_ALIASES)


@pytest.mark.django_db
def test_serializer_expand_supports_plural_only(event):
    with scope(event=event):
        track = Track.objects.create(event=event, name='Expand Track', color='#123456')
        stype = SubmissionType.objects.create(event=event, name='Expand Type', default_duration=30)
        code = event.submitter_access_codes.create(code='EXPANDONLY01')
        code.tracks.add(track)
        code.submission_types.add(stype)

        plural_request = SimpleNamespace(
            event=event,
            query_params=QueryDict('expand=tracks,submission_types'),
        )
        plural_data = SubmitterAccessCodeSerializer(code, context={'request': plural_request}).data
        assert set(plural_data['tracks'][0]) == set(TrackSerializer.Meta.fields)
        assert set(plural_data['submission_types'][0]) == set(SubmissionTypeSerializer.Meta.fields)

        legacy_request = SimpleNamespace(
            event=event,
            query_params=QueryDict('expand=track,submission_type'),
        )
        legacy_data = SubmitterAccessCodeSerializer(code, context={'request': legacy_request}).data
        assert legacy_data['tracks'] == [track.pk]
        assert legacy_data['submission_types'] == [stype.pk]
        assert legacy_data['track'] == track.pk
        assert legacy_data['submission_type'] == stype.pk
