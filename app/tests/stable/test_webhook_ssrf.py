import base64
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from django.urls import reverse
from django_scopes import scope
from rest_framework.test import APIClient

from eventyay.api import webhooks
from eventyay.api.models import WebHook
from eventyay.api.serializers.webhooks import WebHookSerializer
from eventyay.base.models import LogEntry
from eventyay.consts import SizeKey
from eventyay.control.forms.organizer_forms.web_hook_form import WebHookForm
from eventyay.storage import external


PUBLIC_IP = '93.184.216.34'
SAMPLE_ACTION = 'eventyay.event.order.paid'


def resolve_to(mapping):
    """Return a fake getaddrinfo resolver backed by ``mapping``."""

    def getaddrinfo(host, port, *args, **kwargs):
        if host not in mapping:
            raise socket.gaierror('unknown host')
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (addr, port)) for addr in mapping[host]]

    return getaddrinfo


@pytest.fixture
def dns(monkeypatch, settings):
    settings.DEBUG = False
    settings.SITE_URL = 'https://testserver'
    mapping = {'hooks.example': [PUBLIC_IP]}
    monkeypatch.setattr(external.socket, 'getaddrinfo', resolve_to(mapping))
    return mapping


@pytest.fixture
def api_token_client(allow_all_entitlements, organizer, team):
    token = team.tokens.create(name='Webhook SSRF Test')
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f'Token {token.token}')
    return client


@pytest.mark.django_db
@pytest.mark.parametrize(
    'bad_url',
    [
        'http://127.0.0.1/internal',
        'http://10.0.0.5/internal',
        'http://169.254.169.254/latest/meta-data/',
        'http://[::1]/internal',
        'http://unknown.example/webhook',
        'http://mixed.example/webhook',
        'ftp://hooks.example/webhook',
    ],
)
def test_webhook_form_and_api_reject_non_public_urls_when_debug_false(
    dns, organizer, organizer_client, api_token_client, bad_url
):
    dns['mixed.example'] = [PUBLIC_IP, '10.0.0.5']
    dns['127.0.0.1'] = ['127.0.0.1']
    dns['10.0.0.5'] = ['10.0.0.5']
    dns['169.254.169.254'] = ['169.254.169.254']
    dns['::1'] = ['::1']

    form = WebHookForm(
        organizer=organizer,
        data={
            'target_url': bad_url,
            'enabled': True,
            'all_events': True,
            'events': [SAMPLE_ACTION],
        },
    )
    assert not form.is_valid()
    assert 'target_url' in form.errors

    control_resp = organizer_client.post(
        reverse('control:organizer.webhook.add', kwargs={'organizer': organizer.slug}),
        {
            'target_url': bad_url,
            'enabled': 'on',
            'all_events': 'on',
            'events': [SAMPLE_ACTION],
        },
    )
    assert control_resp.status_code == 200
    assert 'public address' in control_resp.content.decode()
    assert not organizer.webhooks.exists()

    api_resp = api_token_client.post(
        f'/api/v1/organizers/{organizer.slug}/webhooks/',
        {
            'enabled': True,
            'target_url': bad_url,
            'all_events': True,
            'limit_events': [],
            'action_types': [SAMPLE_ACTION],
        },
        format='json',
    )
    assert api_resp.status_code == 400
    assert 'target_url' in api_resp.data
    assert not organizer.webhooks.exists()


@pytest.mark.django_db
def test_webhook_form_and_api_accept_public_url_when_debug_false(
    dns, organizer, organizer_client, api_token_client
):
    form = WebHookForm(
        organizer=organizer,
        data={
            'target_url': 'https://hooks.example/orders',
            'enabled': True,
            'all_events': True,
            'events': [SAMPLE_ACTION],
        },
    )
    assert form.is_valid(), form.errors

    serializer = WebHookSerializer(
        data={
            'enabled': True,
            'target_url': 'https://hooks.example/orders',
            'all_events': True,
            'limit_events': [],
            'action_types': [SAMPLE_ACTION],
        },
        context={'organizer': organizer},
    )
    assert serializer.is_valid(), serializer.errors

    api_resp = api_token_client.post(
        f'/api/v1/organizers/{organizer.slug}/webhooks/',
        {
            'enabled': True,
            'target_url': 'https://hooks.example/orders',
            'all_events': True,
            'limit_events': [],
            'action_types': [SAMPLE_ACTION],
        },
        format='json',
    )
    assert api_resp.status_code == 201

    dns['internal.example'] = ['10.0.0.5']
    patch_resp = api_token_client.patch(
        f'/api/v1/organizers/{organizer.slug}/webhooks/{api_resp.data["id"]}/',
        {'target_url': 'http://internal.example/hook'},
        format='json',
    )
    assert patch_resp.status_code == 400
    assert 'target_url' in patch_resp.data

    edit_resp = organizer_client.post(
        reverse(
            'control:organizer.webhook.edit',
            kwargs={'organizer': organizer.slug, 'webhook': api_resp.data['id']},
        ),
        {
            'target_url': 'http://internal.example/hook',
            'enabled': 'on',
            'all_events': 'on',
            'events': [SAMPLE_ACTION],
        },
    )
    assert edit_resp.status_code == 200
    assert 'public address' in edit_resp.content.decode()
    assert WebHook.objects.get(pk=api_resp.data['id']).target_url == 'https://hooks.example/orders'


@pytest.mark.django_db
def test_webhook_form_allows_private_url_when_debug_true(settings, organizer):
    settings.DEBUG = True
    form = WebHookForm(
        organizer=organizer,
        data={
            'target_url': 'http://127.0.0.1:9000/hook',
            'enabled': True,
            'all_events': True,
            'events': [SAMPLE_ACTION],
        },
    )
    assert form.is_valid(), form.errors


@pytest.mark.django_db
@pytest.mark.parametrize('address', ['127.0.0.1', '10.0.0.5', '169.254.169.254', '::1'])
def test_send_webhook_blocks_rebound_internal_address_at_delivery(
    dns, allow_all_entitlements, monkeypatch, organizer, event, address
):
    dns['hooks.example'] = [address]
    send_pinned = MagicMock()
    monkeypatch.setattr(webhooks, 'send_pinned', send_pinned)
    logged = []
    monkeypatch.setattr(webhooks, 'log_event', lambda *args, **kwargs: logged.append((args, kwargs)))

    with scope(organizer=organizer, event=event):
        wh = WebHook.objects.create(organizer=organizer, enabled=True, target_url='https://hooks.example/hook')
        log = LogEntry.objects.create(event=event, content_object=event, action_type=SAMPLE_ACTION)

    event_type = SimpleNamespace(action_type=SAMPLE_ACTION, build_payload=MagicMock(return_value={'ok': True}))
    monkeypatch.setattr(webhooks, 'get_all_webhook_events', lambda: {SAMPLE_ACTION: event_type})

    webhooks.send_webhook.run(log.pk, SAMPLE_ACTION, wh.pk)

    send_pinned.assert_not_called()
    with scope(organizer=organizer):
        call = wh.calls.get()
        assert not call.success
        assert call.return_code == 0
        assert 'public address' in call.response_body
    assert logged[0][1]['error_code'] == 'blocked_url'


@pytest.mark.django_db
def test_send_webhook_pins_validated_address_keeps_auth_and_limits_response(
    allow_all_entitlements, monkeypatch, settings, organizer, event
):
    settings.DEBUG = False
    settings.MAX_SIZE_CONFIG = {**settings.MAX_SIZE_CONFIG, SizeKey.RESPONSE_SIZE_WEBHOOK: 16}
    received = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get('Content-Length', '0') or 0)
            received['host'] = self.headers['Host']
            received['auth'] = self.headers.get('Authorization')
            received['body'] = json.loads(self.rfile.read(length))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'0123456789abcdef_TRUNCATED_PART')

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    monkeypatch.setattr(webhooks, 'resolve_public_addresses', lambda url: ('127.0.0.1',))
    real_getaddrinfo = socket.getaddrinfo

    def no_dns(host, *args, **kwargs):
        if host != '127.0.0.1':
            raise AssertionError(f'hostname {host} was resolved again')
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket, 'getaddrinfo', no_dns)
    # Proxy env vars must not bypass pinned IP delivery.
    monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:9')

    with scope(organizer=organizer, event=event):
        wh = WebHook.objects.create(
            organizer=organizer,
            enabled=True,
            target_url=f'http://alice:secret@hooks.example:{port}/hook',
        )
        log = LogEntry.objects.create(event=event, content_object=event, action_type=SAMPLE_ACTION)

    event_type = SimpleNamespace(
        action_type=SAMPLE_ACTION,
        build_payload=MagicMock(return_value={'notification_id': log.pk, 'action': SAMPLE_ACTION}),
    )
    monkeypatch.setattr(webhooks, 'get_all_webhook_events', lambda: {SAMPLE_ACTION: event_type})

    try:
        webhooks.send_webhook.run(log.pk, SAMPLE_ACTION, wh.pk)
    finally:
        server.shutdown()
        server.server_close()

    expected_auth = 'Basic ' + base64.b64encode(b'alice:secret').decode('ascii')
    assert received == {
        'host': f'hooks.example:{port}',
        'auth': expected_auth,
        'body': {'notification_id': log.pk, 'action': SAMPLE_ACTION},
    }
    with scope(organizer=organizer):
        call = wh.calls.get()
        assert call.success
        assert call.return_code == 200
        assert call.response_body == '0123456789abcdef'
