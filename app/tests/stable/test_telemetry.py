import json

import pytest
import responses
from django.test import override_settings

from eventyay.base.services.telemetry import get_storage_backend, send_telemetry
from eventyay.base.settings import GlobalSettingsObject


@pytest.mark.parametrize(
    ('backend', 'expected'),
    [
        ('django.core.files.storage.FileSystemStorage', 'file'),
        ('django.contrib.staticfiles.storage.StaticFilesStorage', 'file'),
        ('django.contrib.staticfiles.storage.ManifestStaticFilesStorage', 'file'),
        ('storages.backends.s3.S3Storage', 's3'),
        ('storages.backends.gcloud.GoogleCloudStorage', 'gcs'),
        ('storages.backends.azure_storage.AzureStorage', 'azure'),
        ('example.storage.CustomStorage', 'unknown'),
    ],
)
def test_storage_backend_uses_default_storage(backend: str, expected: str) -> None:
    with override_settings(STORAGES={'default': {'BACKEND': backend}}):
        assert get_storage_backend() == expected


@override_settings(STORAGES={'staticfiles': {'BACKEND': 'storages.backends.s3.S3Storage'}})
def test_storage_backend_without_default_is_unknown() -> None:
    assert get_storage_backend() == 'unknown'


@pytest.mark.django_db
@override_settings(STORAGES={'default': {'BACKEND': 'storages.backends.s3.S3Storage'}})
@responses.activate
def test_send_telemetry_reports_s3_storage() -> None:
    endpoint = 'https://telemetry.example.test/collect'
    settings = GlobalSettingsObject().settings
    settings.set('telemetry_enabled', True)
    settings.set('telemetry_endpoint', endpoint)
    responses.post(endpoint, json={'ok': True})

    result = send_telemetry()

    assert result == {'status': 'success'}
    assert len(responses.calls) == 1
    payload = json.loads(responses.calls[0].request.body)
    assert payload['storage_backend'] == 's3'
