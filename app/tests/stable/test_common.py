"""Public utilities with application-specific input and authorization rules."""

import json
import logging
from base64 import b64encode

import pytest
from django.urls import reverse

from eventyay.base import metrics
from eventyay.base.views.redirect import safelink


pytestmark = pytest.mark.django_db


def test_redirect_requires_the_original_signed_destination(client):
    destination = 'https://example.org/path?order=1&lang=en'
    link = safelink(destination)
    response = client.get(link)
    assert response.status_code == 302
    assert response.url == destination
    assert response['X-Robots-Tag'] == 'noindex'

    for invalid in (reverse('redirect'), link.replace('example.org', 'other.org')):
        response = client.get(invalid)
        assert response.status_code == 400
        assert 'Location' not in response


def test_csp_report_records_blocked_resource(client, caplog, monkeypatch):
    report = {
        'document-uri': 'https://example.com/',
        'referrer': '',
        'blocked-uri': 'https://evil.com/malicious.js',
        'violated-directive': 'script-src',
        'original-policy': "script-src 'self'",
    }
    monkeypatch.setattr(logging.getLogger('eventyay'), 'propagate', True)
    response = client.post(
        reverse('csp.report'), json.dumps({'csp-report': report}), content_type='application/csp-report'
    )
    assert response.status_code == 200
    assert any(
        record.name == 'eventyay.security.csp'
        and report['blocked-uri'] in record.getMessage()
        and report['violated-directive'] in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.parametrize('body', ['{}', '{bad json}', '', '{"csp-report": {}}'])
def test_csp_rejects_missing_or_malformed_reports(client, body):
    response = client.post(reverse('csp.report'), data=body, content_type='application/json')
    assert response.status_code == 400


def test_metrics_require_enabled_monitoring_and_valid_credentials(client, settings, monkeypatch):
    # Exercise the HTTP authentication and exposition contract independently of
    # PostgreSQL table estimates and the deployment's Redis and Celery queues.
    sample = {'eventyay_model_instances': {'{model="base.event"}': 17}}
    monkeypatch.setattr(metrics, 'metric_values', lambda: sample)
    settings.METRICS_USER = 'monitor'
    settings.METRICS_PASSPHRASE = 'secret'
    credentials = 'Basic ' + b64encode(b'monitor:secret').decode()
    url = reverse('metrics')
    settings.METRICS_ENABLED = False
    assert client.get(url, HTTP_AUTHORIZATION=credentials).status_code == 401

    settings.METRICS_ENABLED = True
    assert client.get(url).status_code == 401
    for header in ('Bearer secret', 'Basic ' + b64encode(b'monitor:wrong').decode()):
        response = client.get(url, HTTP_AUTHORIZATION=header)
        assert response.status_code == 401
        assert response['WWW-Authenticate'] == 'Basic realm="metrics"'

    response = client.get(url, HTTP_AUTHORIZATION=credentials)
    assert response.status_code == 200
    assert response.content == b'eventyay_model_instances{model="base.event"} 17\n'


def test_states_returns_local_codes_only_for_supported_countries(client):
    url = reverse('js_helpers.states')
    states = client.get(url, {'country': 'US'}).json()['data']
    assert {'name': 'California', 'code': 'CA'} in states
    assert client.get(url, {'country': 'XX'}).json() == {'data': []}
