"""Verify that the Talk API schema docs match SubmitterAccessCodeSerializer (#7917)."""

from pathlib import Path

import pytest
import yaml

from eventyay.api.serializers.access_code import SubmitterAccessCodeSerializer


SCHEMA_PATH = Path(__file__).resolve().parents[3] / 'doc' / 'api-reference' / 'talk-schema.yml'
LEGACY_ALIASES = {'track', 'submission_type'}
PLURAL_FIELDS = {'tracks', 'submission_types'}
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
    properties = schema['components']['schemas']['SubmitterAccessCode']['properties']

    assert set(properties) == set(SubmitterAccessCodeSerializer.Meta.fields) | LEGACY_ALIASES
    for name in PLURAL_FIELDS:
        assert properties[name]['type'] == 'array'
        assert properties[name]['items'] == {'type': 'integer'}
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
