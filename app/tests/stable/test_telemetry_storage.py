import pytest
from django.test import override_settings

from eventyay.base.services.telemetry import get_storage_backend


@pytest.mark.parametrize(
    ('backend', 'expected'),
    (
        ('django.core.files.storage.FileSystemStorage', 'file'),
        ('storages.backends.s3.S3Storage', 's3'),
        ('storages.backends.gcloud.GoogleCloudStorage', 'gcs'),
        ('storages.backends.azure_storage.AzureStorage', 'azure'),
        ('example.CustomStorage', 'unknown'),
    ),
)
def test_storage_backend_follows_storages_setting(settings, backend, expected):
    with override_settings(STORAGES={**settings.STORAGES, 'default': {'BACKEND': backend}}):
        assert get_storage_backend() == expected
