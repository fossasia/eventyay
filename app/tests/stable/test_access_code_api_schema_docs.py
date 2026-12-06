"""Verify that the Talk API schema docs match SubmitterAccessCodeSerializer (#7917)."""

from pathlib import Path
from types import SimpleNamespace

import jsonschema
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
    'tracks': ('ExpandedTrack', TrackSerializer, ('name', 'description')),
    'submission_types': ('ExpandedSubmissionType', SubmissionTypeSerializer, ('name',)),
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


def _openapi_to_jsonschema(node):
    """Translate OpenAPI 3.0.3 ``nullable: true`` into JSON Schema Draft 7 types."""
    if isinstance(node, list):
        return [_openapi_to_jsonschema(item) for item in node]
    if not isinstance(node, dict):
        return node
    converted = {key: _openapi_to_jsonschema(value) for key, value in node.items() if key != 'nullable'}
    if node.get('nullable') and 'type' in converted and isinstance(converted['type'], str):
        converted['type'] = [converted['type'], 'null']
    return converted


def _validate_against_component(schema, component_name, payload):
    """Validate a serialized payload against a component schema in talk-schema.yml."""
    component_schema = {
        '$schema': 'http://json-schema.org/draft-07/schema#',
        'components': _openapi_to_jsonschema(schema['components']),
        **_openapi_to_jsonschema(schema['components']['schemas'][component_name]),
    }
    jsonschema.validate(instance=payload, schema=component_schema)


def test_response_schema_matches_serializer_fields_and_legacy_aliases(schema):
    schemas = schema['components']['schemas']
    properties = schemas['SubmitterAccessCode']['properties']

    assert set(properties) == set(SubmitterAccessCodeSerializer.Meta.fields) | LEGACY_ALIASES
    for field_name, (ref_name, nested_serializer, translatable_fields) in EXPANDED_SCHEMA_REFS.items():
        items = properties[field_name]['items']
        assert properties[field_name]['type'] == 'array'
        assert items == {
            'oneOf': [
                {'type': 'integer'},
                {'$ref': f'#/components/schemas/{ref_name}'},
            ]
        }
        expanded_props = schemas[ref_name]['properties']
        assert set(expanded_props) == set(nested_serializer.Meta.fields)
        for translatable_field in translatable_fields:
            assert expanded_props[translatable_field] == {
                'oneOf': [
                    {'$ref': '#/components/schemas/Multi-language string'},
                    {'type': 'string'},
                ]
            }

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


@pytest.mark.django_db
def test_localized_and_unlocalized_expanded_responses_validate_against_schema(schema, event):
    with scope(event=event):
        event.locales = ['en', 'de']
        event.save()
        track = Track.objects.create(
            event=event,
            name={'en': 'English Track', 'de': 'Deutscher Track'},
            description={'en': 'English description', 'de': 'Deutsche Beschreibung'},
            color='#123456',
        )
        stype = SubmissionType.objects.create(
            event=event,
            name={'en': 'English Type', 'de': 'Deutscher Typ'},
            default_duration=30,
        )
        code = event.submitter_access_codes.create(code='LOCALIZED01')
        code.tracks.add(track)
        code.submission_types.add(stype)

        request = SimpleNamespace(
            event=event,
            query_params=QueryDict('expand=tracks,submission_types'),
        )
        unlocalized = SubmitterAccessCodeSerializer(code, context={'request': request}).data
        assert isinstance(unlocalized['tracks'][0]['name'], dict)
        assert isinstance(unlocalized['tracks'][0]['description'], dict)
        assert isinstance(unlocalized['submission_types'][0]['name'], dict)
        _validate_against_component(schema, 'SubmitterAccessCode', unlocalized)

        localized = SubmitterAccessCodeSerializer(
            code,
            context={'request': request, 'override_locale': 'en'},
        ).data
        assert isinstance(localized['tracks'][0]['name'], str)
        assert isinstance(localized['tracks'][0]['description'], str)
        assert isinstance(localized['submission_types'][0]['name'], str)
        _validate_against_component(schema, 'SubmitterAccessCode', localized)


@pytest.mark.django_db
def test_patch_preservation_requires_omitting_both_plural_and_legacy_alias(event):
    with scope(event=event):
        track_a = Track.objects.create(event=event, name='Track A', color='#111111')
        track_b = Track.objects.create(event=event, name='Track B', color='#222222')
        type_a = SubmissionType.objects.create(event=event, name='Type A', default_duration=30)
        type_b = SubmissionType.objects.create(event=event, name='Type B', default_duration=45)
        code = event.submitter_access_codes.create(code='PATCHPRES01', maximum_uses=1)
        code.tracks.set([track_a])
        code.submission_types.set([type_a])

        request = SimpleNamespace(event=event, query_params=QueryDict())

        # Omitting both plural fields and legacy aliases preserves restrictions.
        serializer = SubmitterAccessCodeSerializer(
            code,
            data={'maximum_uses': 3},
            partial=True,
            context={'request': request},
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert list(code.tracks.values_list('pk', flat=True)) == [track_a.pk]
        assert list(code.submission_types.values_list('pk', flat=True)) == [type_a.pk]

        # Supplying only a legacy singular alias updates the restriction even when the plural field is omitted.
        serializer = SubmitterAccessCodeSerializer(
            code,
            data={'track': track_b.pk, 'submission_type': type_b.pk},
            partial=True,
            context={'request': request},
        )
        assert serializer.is_valid(), serializer.errors
        serializer.save()
        assert list(code.tracks.values_list('pk', flat=True)) == [track_b.pk]
        assert list(code.submission_types.values_list('pk', flat=True)) == [type_b.pk]
