import pytest
from django.test import override_settings

from eventyay.base.services.telemetry import get_storage_backend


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
