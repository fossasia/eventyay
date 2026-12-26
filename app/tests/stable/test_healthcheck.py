"""
Tests for health and status endpoints.
"""

import pytest
from django.db import DatabaseError
from django.urls import reverse


@pytest.mark.django_db
class TestHealthcheck:
    """Test the /healthcheck/ endpoint."""

    def test_successful_probe(self, client):
        assert reverse('healthcheck') == '/healthcheck/'
        response = client.get('/healthcheck/')
        assert response.status_code == 200
        assert response.content == b''
        assert 'text/html' in response['Content-Type']

    def test_healthcheck_db_unavailable(self, client, mocker):
        """Healthcheck returns 503 when the database probe fails."""
        mocker.patch(
            'eventyay.base.models.User.objects.exists',
            side_effect=DatabaseError('Database connection failed'),
        )
        response = client.get(reverse('healthcheck'))
        assert response.status_code == 503
        assert response.content == b'Database not available.'

    def test_healthcheck_cache_unavailable(self, client, mocker):
        """Healthcheck returns 503 when the cache probe fails."""
        mocker.patch(
            'django.core.cache.cache.set',
            side_effect=ConnectionError('Cache unavailable'),
        )
        response = client.get(reverse('healthcheck'))
        assert response.status_code == 503
        assert response.content == b'Cache not available.'
