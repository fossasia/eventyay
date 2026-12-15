import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from python_http_client.exceptions import HTTPError

from eventyay.base.gmail.errors import GmailDailyLimitError, GmailPermanentError, GmailTemporaryError
from eventyay.control.views import global_settings


@pytest.mark.parametrize(
    ('vendor', 'backend', 'error', 'log_message'),
    [
        (
            'sendgrid',
            'eventyay.control.views.global_settings.SendGridEmail',
            HTTPError(401, 'internal response', b'', {}),
            'Admin SendGrid test failed',
        ),
        (
            'gmail_api',
            'eventyay.base.gmail.resolver.get_gmail_mail_backend',
            ImportError('internal import details'),
            'Admin Gmail test failed because dependencies are missing',
        ),
    ],
)
def test_test_email_logs_diagnostics(rf, monkeypatch, caplog, vendor, backend, error, log_message):
    settings = SimpleNamespace(
        get=lambda key: 'sender@example.org' if key == 'mail_from' else None,
        email_vendor=vendor,
        send_grid_api_key='test-key',
    )
    monkeypatch.setattr(global_settings, 'GlobalSettingsObject', lambda: SimpleNamespace(settings=settings))
    monkeypatch.setattr(backend, Mock(side_effect=error))
    request = rf.post(
        '/admin/settings/test-email', {'test_email': 'recipient@example.org'}, HTTP_ACCEPT='application/json'
    )

    response = global_settings.GlobalSettingsTestEmailView().post(request)

    body = json.loads(response.content)
    assert body['status'] == 'error'
    assert 'internal' not in body['message']
    entry = next(record for record in caplog.records if record.getMessage() == log_message)
    assert entry.exc_info[1] is error


@pytest.mark.parametrize(
    ('exception_type', 'http_status', 'expected_status'),
    [(GmailTemporaryError, 503, 'warning'), (GmailDailyLimitError, 403, 'error'), (GmailPermanentError, 401, 'error')],
)
def test_gmail_test_logs_classification_without_provider_text(
    rf, monkeypatch, caplog, exception_type, http_status, expected_status
):
    settings = SimpleNamespace(get=lambda key: 'sender@example.org', email_vendor='gmail_api')
    monkeypatch.setattr(global_settings, 'GlobalSettingsObject', lambda: SimpleNamespace(settings=settings))

    def fail(**kwargs):
        error = RuntimeError('private provider detail')
        error.resp = SimpleNamespace(status=http_status)
        raise exception_type(str(error)) from error

    monkeypatch.setattr(
        'eventyay.base.gmail.resolver.get_gmail_mail_backend', lambda **kwargs: SimpleNamespace(test=fail)
    )
    request = rf.post(
        '/admin/settings/test-email', {'test_email': 'recipient@example.org'}, HTTP_ACCEPT='application/json'
    )

    response = global_settings.GlobalSettingsTestEmailView().post(request)

    assert json.loads(response.content)['status'] == expected_status
    assert 'private provider detail' not in response.content.decode()
    assert 'private provider detail' not in caplog.text
    assert f'{exception_type.__name__}, HTTP status={http_status}' in caplog.text
