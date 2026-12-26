import socket
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from celery.exceptions import Retry
from django.test import override_settings
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from eventyay.api import webhooks
from eventyay.api.models import WebHookCall
from eventyay.base.models import Event, LogEntry, Organizer
from eventyay.base.services import update_check
from eventyay.base.settings import GlobalSettingsObject
from eventyay.features.analytics.graphs import utils as graph_utils
from eventyay.features.importers import conftool
from eventyay.features.integrations.platforms.storage import nanocdn


# The server drops each connection after this many seconds, so a call without a timeout fails slowly instead of hanging.
SILENT_SERVER_HOLD = 10


@pytest.fixture
def silent_server_url():
    """A server that accepts connections and never sends a byte back."""
    sock = socket.create_server(('127.0.0.1', 0))
    sock.settimeout(0.2)
    stop = threading.Event()

    def serve():
        conns = []
        while not stop.is_set():
            try:
                conns.append((sock.accept()[0], time.monotonic()))
            except TimeoutError:
                pass
            for conn, opened in conns:
                if time.monotonic() - opened > SILENT_SERVER_HOLD:
                    conn.close()
        for conn, _ in conns:
            conn.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield f'http://127.0.0.1:{sock.getsockname()[1]}/'
    stop.set()
    thread.join()
    sock.close()


def test_nanocdn_request_times_out_instead_of_hanging(silent_server_url, monkeypatch):
    monkeypatch.setattr(nanocdn, 'HTTP_REQUEST_TIMEOUT', (1, 1))
    with override_settings(NANOCDN_URL=silent_server_url):
        storage = nanocdn.NanoCDNStorage()
    start = time.monotonic()
    with pytest.raises(requests.Timeout):
        storage.exists('pub/file.txt')
    assert time.monotonic() - start < SILENT_SERVER_HOLD / 2


def test_schedule_widget_falls_back_when_server_is_silent(silent_server_url, monkeypatch):
    monkeypatch.setattr(graph_utils, 'HTTP_REQUEST_TIMEOUT', (1, 1))
    event = SimpleNamespace(pk=1, config={'pretalx': {'url': silent_server_url}})
    start = time.monotonic()
    assert graph_utils.get_schedule(event) == {}
    assert time.monotonic() - start < SILENT_SERVER_HOLD / 2


def test_conftool_export_times_out_instead_of_hanging(silent_server_url, monkeypatch):
    monkeypatch.setattr(conftool, 'CONFTOOL_REQUEST_TIMEOUT', (1, 1))
    start = time.monotonic()
    with pytest.raises(requests.Timeout):
        conftool.fetch_schedule_from_conftool(silent_server_url, 'secret')
    assert time.monotonic() - start < SILENT_SERVER_HOLD / 2


@pytest.mark.django_db
def test_update_check_records_unavailable_when_server_is_silent(silent_server_url, monkeypatch):
    monkeypatch.setattr(update_check, 'HTTP_REQUEST_TIMEOUT', (1, 1))
    real_post = requests.post
    monkeypatch.setattr(update_check.requests, 'post', lambda url, **kwargs: real_post(silent_server_url, **kwargs))
    settings = GlobalSettingsObject().settings
    settings.set('update_check_perform', True)
    start = time.monotonic()
    update_check.update_check()
    assert time.monotonic() - start < SILENT_SERVER_HOLD / 2
    assert GlobalSettingsObject().settings.update_check_result == {'error': 'unavailable'}


@pytest.mark.django_db
def test_webhook_to_silent_endpoint_times_out_and_is_retried(silent_server_url, monkeypatch):
    monkeypatch.setattr(webhooks, 'HTTP_REQUEST_TIMEOUT', (1, 1), raising=False)
    # plan limits are tested elsewhere; this test is only about the timeout
    monkeypatch.setattr(webhooks, 'check_entitlement', lambda *args, **kwargs: SimpleNamespace(allowed=True))
    organizer = Organizer.objects.create(name='Webhook timeout', slug='webhook-timeout')
    event = Event.objects.create(organizer=organizer, name='Event', slug='event', date_from=now())
    event_type = SimpleNamespace(
        action_type='eventyay.event.order.paid', build_payload=Mock(return_value={'test': True})
    )
    monkeypatch.setattr(webhooks, 'get_all_webhook_events', lambda: {event_type.action_type: event_type})
    with scope(event=event, organizer=organizer):
        log = LogEntry.objects.create(event=event, content_object=event, action_type=event_type.action_type)
        webhook = organizer.webhooks.create(enabled=True, target_url=silent_server_url, all_events=True)
        webhook.listeners.create(action_type=event_type.action_type)
    retry = Mock(side_effect=Retry())
    monkeypatch.setattr(webhooks.send_webhook, 'retry', retry)

    start = time.monotonic()
    with pytest.raises(Retry):
        webhooks.send_webhook.run(log.pk, event_type.action_type, webhook.pk)
    assert time.monotonic() - start < SILENT_SERVER_HOLD / 2
    retry.assert_called_once()
    with scopes_disabled():
        call = WebHookCall.objects.get(webhook=webhook)
    assert call.return_code == 0
    assert 'timed out' in call.response_body.lower()
