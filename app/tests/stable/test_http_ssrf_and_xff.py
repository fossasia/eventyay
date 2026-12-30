import datetime
import ipaddress
import json
import socket
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests
from celery.exceptions import MaxRetriesExceededError
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.contrib.staticfiles import finders
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django_scopes import scope
from urllib3.util import connection as urllib3_connection

from eventyay.api import webhooks
from eventyay.base.email import CustomSMTPBackend, UnembellishedMailRenderer
from eventyay.base.gmail.resolver import get_fallback_mail_backend
from eventyay.base.models import LogEntry
from eventyay.base.services.mail import convert_image_to_cid, get_mail_backend, replace_images_with_cid_paths
from eventyay.base.settings import GlobalSettingsObject
from eventyay.helpers import http
from eventyay.helpers.http import get_client_ip, is_public_address, resolve_public_host, smtp_reachable
from eventyay.orga.forms.email import SMTP_HOST_NOT_PUBLIC, CentralMailSettingsForm
from eventyay.storage import external
from eventyay.storage.external import safe_outbound_request


PUBLIC_IP = '93.184.216.34'
OTHER_PUBLIC_IP = '93.184.216.35'
PROXY_IP = '10.0.0.9'
STATIC_IMAGE = 'pretixbase/img/flags/tg.png'
LOCMEM_CACHE = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}


def gai(*ips):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 0)) for ip in ips]


@pytest.fixture(autouse=True)
def no_environment_proxies(monkeypatch):
    for name in ('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy', 'REQUESTS_CA_BUNDLE', 'CURL_CA_BUNDLE'):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    # Keep urllib from falling back to system proxy settings, e.g. on macOS.
    monkeypatch.setenv('no_proxy', 'unused.invalid')


@pytest.fixture
def dns(monkeypatch):
    mapping = {'public.example': [PUBLIC_IP], 'internal.example': ['10.0.0.5']}
    real_getaddrinfo = socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        if host in mapping:
            return gai(*mapping[host])
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise socket.gaierror('unknown host') from None
        return real_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, 'getaddrinfo', getaddrinfo)
    return mapping


@pytest.fixture
def server(dns, monkeypatch):
    """Local HTTP server that receives every connection made to a public address."""
    state = SimpleNamespace(connections=[], requests=[], request_headers=[], redirects={}, failing={}, tunnels=[], tls=None)

    class Handler(BaseHTTPRequestHandler):
        def respond(self):
            body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            state.requests.append((self.command, self.headers['Host'], self.path, body))
            state.request_headers.append(dict(self.headers))
            if self.path in state.redirects:
                self.send_response(302)
                self.send_header('Location', state.redirects[self.path])
                content = b''
            else:
                self.send_response(200)
                content = b'PNG'
            self.send_header('Content-Length', str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        do_GET = do_POST = respond

        def do_CONNECT(self):
            state.tunnels.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.close_connection = True
            try:
                self.connection = state.tls.wrap_socket(self.connection, server_side=True)
            except ssl.SSLError:
                return
            self.rfile = self.connection.makefile('rb')
            self.wfile = self.connection.makefile('wb', buffering=0)
            self.handle_one_request()
            self.connection.close()

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    real_create_connection = urllib3_connection.create_connection

    def create_connection(address, *args, **kwargs):
        state.connections.append(address)
        if address[0] in state.failing:
            raise state.failing[address[0]]
        assert address[0] in (PUBLIC_IP, OTHER_PUBLIC_IP, PROXY_IP)
        return real_create_connection(httpd.server_address, *args, **kwargs)

    monkeypatch.setattr(urllib3_connection, 'create_connection', create_connection)
    yield state
    httpd.shutdown()
    httpd.server_close()


@pytest.mark.parametrize(
    ('ip', 'expected'),
    [
        ('100.63.255.255', True),
        ('100.64.0.0', False),
        ('100.64.0.1', False),
        ('100.127.255.255', False),
        ('100.128.0.0', True),
        ('::ffff:100.64.0.1', False),
        ('64:ff9b::6440:1', False),  # NAT64 for 100.64.0.1
        ('::7f00:1', False),  # IPv4-compatible 127.0.0.1
        ('fec0::1', False),
        ('224.0.0.1', False),
        ('2606:4700::1111', True),
    ],
)
def test_is_public_address(ip, expected):
    assert is_public_address(ipaddress.ip_address(ip)) is expected


@pytest.mark.parametrize(
    'url',
    [
        'file:///etc/passwd',
        'http://127.0.0.1/hook',
        'http://100.64.0.1/hook',
        'http://internal.example/hook',
        'http://unknown.example/hook',
        'http://public.example:99999/hook',
        'http://[::1/hook',
    ],
)
def test_safe_outbound_request_refuses_invalid_and_non_public_targets(server, url):
    with pytest.raises(requests.RequestException, match='Blocked outbound target'):
        safe_outbound_request('GET', url, timeout=5)
    assert server.connections == []


def test_safe_outbound_request_pins_vetted_ip(server):
    response = safe_outbound_request('GET', 'http://public.example/img.png', timeout=5)

    assert response.content == b'PNG'
    assert server.connections == [(PUBLIC_IP, 80)]
    assert server.requests == [('GET', 'public.example', '/img.png', b'')]


def test_safe_outbound_request_asks_environment_proxy_for_vetted_ip(server, monkeypatch):
    monkeypatch.setenv('http_proxy', f'http://{PROXY_IP}:3128')

    response = safe_outbound_request('GET', 'http://public.example/img.png', timeout=5)

    assert response.content == b'PNG'
    assert response.url == 'http://public.example/img.png'
    assert server.connections == [(PROXY_IP, 3128)]
    assert server.requests == [('GET', 'public.example', f'http://{PUBLIC_IP}/img.png', b'')]

    with pytest.raises(requests.RequestException, match='Blocked outbound target'):
        safe_outbound_request('GET', 'http://internal.example/', timeout=5)
    assert len(server.connections) == 1

    monkeypatch.setenv('no_proxy', 'public.example')
    safe_outbound_request('GET', 'http://public.example/img.png', timeout=5)
    assert server.connections[-1] == (PUBLIC_IP, 80)


@pytest.fixture
def tls_proxy(server, monkeypatch, tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, 'public.example')])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName('public.example')]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
        .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = tmp_path / 'cert.pem', tmp_path / 'key.pem'
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    server.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.tls.load_cert_chain(cert_file, key_file)
    server.sni = []
    server.tls.sni_callback = lambda sock, sni, context: server.sni.append(sni)
    monkeypatch.setenv('https_proxy', f'http://{PROXY_IP}:3128')
    monkeypatch.setenv('REQUESTS_CA_BUNDLE', str(cert_file))
    return server


def test_safe_outbound_request_checks_tls_hostname_through_proxy(dns, tls_proxy):
    response = safe_outbound_request('POST', 'https://public.example/hook', json={'a': 1}, timeout=5)

    assert response.content == b'PNG'
    assert tls_proxy.connections == [(PROXY_IP, 3128)]
    assert tls_proxy.tunnels == [f'{PUBLIC_IP}:443']
    assert tls_proxy.sni == ['public.example']
    assert tls_proxy.requests[0][:3] == ('POST', 'public.example', '/hook')

    dns['other.example'] = [PUBLIC_IP]
    with pytest.raises(requests.exceptions.SSLError):
        safe_outbound_request('GET', 'https://other.example/hook', timeout=5)


def test_safe_outbound_request_passes_verify_and_timeout(dns):
    with patch.object(external.HTTPAdapter, 'send', side_effect=requests.ReadTimeout) as send:
        with pytest.raises(requests.ReadTimeout):
            safe_outbound_request('GET', 'https://public.example/', timeout=7, verify=False)
    assert send.call_args.kwargs['verify'] is False
    assert send.call_args.kwargs['timeout'] == 7


@pytest.mark.parametrize('error', [TimeoutError('timed out'), ConnectionRefusedError('refused')])
def test_safe_outbound_request_tries_next_address_after_connect_failure(dns, server, error):
    dns['public.example'] = [PUBLIC_IP, OTHER_PUBLIC_IP]
    server.failing[PUBLIC_IP] = error

    response = safe_outbound_request('POST', 'http://public.example/hook', json={'a': 1}, timeout=5)

    assert response.status_code == 200
    assert server.connections == [(PUBLIC_IP, 80), (OTHER_PUBLIC_IP, 80)]


def test_safe_outbound_request_raises_timeout_when_all_addresses_time_out(dns, server):
    dns['public.example'] = [PUBLIC_IP, OTHER_PUBLIC_IP]
    server.failing = {PUBLIC_IP: TimeoutError(), OTHER_PUBLIC_IP: TimeoutError()}

    with pytest.raises(requests.ConnectTimeout):
        safe_outbound_request('GET', 'http://public.example/', timeout=5)
    assert len(server.connections) == 2


@pytest.mark.parametrize('location', ['http://127.0.0.1/secret', 'http://internal.example/', 'http://[::1/'])
def test_safe_outbound_request_blocks_unsafe_redirect(server, location):
    server.redirects['/img.png'] = location
    with pytest.raises(requests.RequestException, match='Blocked outbound target'):
        safe_outbound_request('GET', 'http://public.example/img.png', timeout=5, allow_redirects=True)
    assert len(server.requests) == 1


def test_safe_outbound_request_follows_public_redirect_only_when_allowed(dns, server):
    dns['cdn.example'] = [OTHER_PUBLIC_IP]
    server.redirects['/img.png'] = 'http://cdn.example/final.png'

    response = safe_outbound_request('GET', 'http://public.example/img.png', timeout=5, allow_redirects=True)
    assert response.content == b'PNG'
    assert server.connections == [(PUBLIC_IP, 80), (OTHER_PUBLIC_IP, 80)]
    assert server.requests[-1][:3] == ('GET', 'cdn.example', '/final.png')

    response = safe_outbound_request('POST', 'http://public.example/img.png', json={'a': 1}, timeout=5)
    assert response.status_code == 302
    assert len(server.requests) == 3

    response = safe_outbound_request(
        'POST', 'http://public.example/img.png', json={'a': 1}, timeout=5, allow_redirects=True
    )
    assert server.requests[-1] == ('GET', 'cdn.example', '/final.png', b'')


def test_safe_outbound_request_limits_redirects(server):
    server.redirects['/loop'] = '/loop'
    with pytest.raises(requests.TooManyRedirects):
        safe_outbound_request('GET', 'http://public.example/loop', timeout=5, allow_redirects=True)
    assert len(server.requests) == external.MAX_OUTBOUND_REDIRECTS + 1


def test_safe_outbound_request_keeps_authorization_on_same_origin_redirect(server):
    server.redirects['/img.png'] = 'http://public.example/final.png'

    response = safe_outbound_request(
        'GET',
        'http://user:secret@public.example/img.png',
        timeout=5,
        allow_redirects=True,
    )

    assert response.content == b'PNG'
    assert len(server.requests) == 2
    assert server.requests[1][2] == '/final.png'
    assert server.request_headers[1].get('Authorization', '').startswith('Basic ')


def test_safe_outbound_request_strips_authorization_on_cross_origin_redirect(dns, server):
    dns['other.example'] = [OTHER_PUBLIC_IP]
    server.redirects['/img.png'] = 'http://other.example/final.png'

    safe_outbound_request(
        'GET',
        'http://user:secret@public.example/img.png',
        timeout=5,
        allow_redirects=True,
    )

    assert len(server.requests) == 2
    assert 'Authorization' not in server.request_headers[1]


def test_safe_outbound_request_rejects_redirect_with_invalid_port(server):
    server.redirects['/img.png'] = 'http://public.example:99999/final.png'
    with pytest.raises(requests.RequestException, match='Blocked outbound target'):
        safe_outbound_request(
            'GET',
            'http://public.example/img.png',
            timeout=5,
            allow_redirects=True,
        )
    assert len(server.requests) == 1


def test_convert_image_to_cid_uses_safe_outbound_request():
    with patch(
        'eventyay.base.services.mail.safe_outbound_request', side_effect=requests.RequestException('blocked')
    ) as mock_req:
        assert convert_image_to_cid('https://example.com/redirect.png', 'cid1') is None
        mock_req.assert_called_once_with(
            'GET', 'https://example.com/redirect.png', verify=True, timeout=15, allow_redirects=True
        )


def test_convert_image_to_cid_embeds_public_image_only(server):
    server.redirects['/img.png'] = '/final.png'
    image = convert_image_to_cid('http://public.example/img.png', 'cid1')
    assert image.get_payload(decode=True) == b'PNG'
    assert convert_image_to_cid('http://internal.example/img.png', 'cid2') is None


@pytest.fixture
def media_root(settings, tmp_path):
    settings.SITE_URL = 'https://internal.example/'
    settings.MEDIA_ROOT = tmp_path / 'media'
    settings.STATIC_ROOT = tmp_path / 'static'
    for name in ('pub/thumbs/logo.webp', 'pub/thumbs/my logo.webp', 'pub/style.css', 'priv/secret.png'):
        path = settings.MEDIA_ROOT / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'LOCAL')
    return settings.MEDIA_ROOT


@pytest.mark.parametrize(
    'src',
    [
        'https://internal.example/media/pub/thumbs/logo.webp',
        'https://internal.example//media/pub/thumbs/logo.webp',
        'https://internal.example:443/media/pub/thumbs/my%20logo.webp?v=1',
        '/media/pub/thumbs/logo.webp',
    ],
)
def test_convert_image_to_cid_reads_local_media(server, media_root, src):
    image = convert_image_to_cid(src, 'cid1')
    assert image.get_payload(decode=True) == b'LOCAL'
    assert image.get_content_subtype() == 'webp'
    assert server.connections == []


def test_convert_image_to_cid_reads_local_static(server, media_root, settings):
    expected = Path(finders.find(STATIC_IMAGE)).read_bytes()
    for src in (f'/static/{STATIC_IMAGE}', f'https://internal.example/static/{STATIC_IMAGE}'):
        assert convert_image_to_cid(src, 'cid1').get_payload(decode=True) == expected

    collected = settings.STATIC_ROOT / 'collected.png'
    collected.parent.mkdir()
    collected.write_bytes(b'STATIC')
    assert convert_image_to_cid('/static/collected.png', 'cid1').get_payload(decode=True) == b'STATIC'
    assert server.connections == []


@pytest.mark.parametrize(
    'src',
    [
        'https://internal.example/media/priv/secret.png',
        'https://internal.example/media/pub/../priv/secret.png',
        'https://internal.example/media/pub/%2e%2e/priv/secret.png',
        'https://internal.example/media/pub/style.css',
        'https://internal.example/media/pub/missing.png',
        'https://internal.example/media/pub/a%00.png',
        'https://internal.example/static/../media/priv/secret.png',
        'https://internal.example:8443/media/pub/thumbs/logo.webp',
        'http://internal.example/media/pub/thumbs/logo.webp',
        'https://127.0.0.1/media/pub/thumbs/logo.webp',
        'file:///media/pub/thumbs/logo.webp',
    ],
)
def test_convert_image_to_cid_only_reads_public_local_images(server, media_root, src):
    assert convert_image_to_cid(src, 'cid1') is None
    assert server.connections == []


def test_convert_image_to_cid_fetches_images_missing_locally(server, media_root, settings):
    settings.SITE_URL = 'http://public.example/'
    image = convert_image_to_cid('http://public.example/media/pub/missing.png', 'cid1')
    assert image.get_payload(decode=True) == b'PNG'


def test_email_logo_is_embedded_when_site_resolves_privately(event, server, media_root):
    (media_root / 'pub' / 'header.png').write_bytes(Path(finders.find(STATIC_IMAGE)).read_bytes())
    with scope(event=event):
        event.settings.set('logo_image', 'file://pub/header.png')
        html = UnembellishedMailRenderer(event).render('Body', '', 'Subject', None, None)
    _, images = replace_images_with_cid_paths(html)
    logos = [src for src in images if not src.startswith('data:')]
    assert len(logos) == 1
    assert '/media/pub/thumbs/' in logos[0]
    assert convert_image_to_cid(logos[0], 'cid1') is not None
    assert server.connections == []


@pytest.fixture
def deliver_webhook(event, organizer, monkeypatch, allow_all_entitlements):
    event_type = SimpleNamespace(action_type='eventyay.event.changed', build_payload=lambda log: {'a': 1})
    monkeypatch.setattr(webhooks, 'get_all_webhook_events', lambda: {event_type.action_type: event_type})
    monkeypatch.setattr(webhooks.send_webhook, 'retry', MagicMock(side_effect=MaxRetriesExceededError()))

    def deliver(url):
        with scope(event=event, organizer=organizer):
            log = LogEntry.objects.create(event=event, content_object=event, action_type=event_type.action_type)
            webhook = organizer.webhooks.create(enabled=True, target_url=url, all_events=True)
            webhooks.send_webhook.run(log.pk, event_type.action_type, webhook.pk)
            return webhook.calls.get()

    return deliver


def test_send_webhook_posts_to_vetted_address_with_timeout(server, deliver_webhook):
    with patch.object(webhooks, 'safe_outbound_request', wraps=safe_outbound_request) as send:
        call = deliver_webhook('http://public.example/hook')
    assert send.call_args.kwargs['timeout'] == webhooks.WEBHOOK_TIMEOUT
    assert (call.success, call.return_code, call.response_body) == (True, 200, 'PNG')
    method, host, path, body = server.requests[0]
    assert (method, host, path, json.loads(body)) == ('POST', 'public.example', '/hook', {'a': 1})


def test_send_webhook_does_not_follow_redirects(server, deliver_webhook):
    server.redirects['/hook'] = '/elsewhere'
    assert deliver_webhook('http://public.example/hook').return_code == 302
    assert len(server.requests) == 1


def test_send_webhook_records_blocked_target(server, deliver_webhook):
    call = deliver_webhook('http://100.64.0.1/hook')
    assert (call.success, call.return_code) == (False, 0)
    assert call.response_body.startswith('Blocked outbound target')
    assert server.connections == []


@pytest.fixture
def smtp_connect(monkeypatch):
    connect = MagicMock()
    monkeypatch.setattr(socket, 'create_connection', connect)
    return connect


@pytest.mark.parametrize('ip', ['169.254.169.254', '127.0.0.1', '100.64.0.1'])
def test_smtp_reachable_blocks_non_public(dns, smtp_connect, ip):
    dns['mail.example'] = [ip]
    assert smtp_reachable('mail.example', 25) is False
    smtp_connect.assert_not_called()


def test_event_mail_backend_uses_pinned_smtp_target(event, dns, smtp_connect):
    store_smtp(event, 'public.example')
    backend = event.get_mail_backend()
    assert backend.connection_host == PUBLIC_IP
    assert backend.host == 'public.example'


def test_smtp_reachable_connects_to_vetted_ip(dns, smtp_connect):
    assert smtp_reachable('public.example', 25) is True
    assert smtp_connect.call_args.args[0] == (PUBLIC_IP, 25)


def test_smtp_reachable_tries_remaining_vetted_ips_on_oserror(dns, smtp_connect):
    dns['public.example'] = [PUBLIC_IP, OTHER_PUBLIC_IP]
    smtp_connect.side_effect = [OSError('unreachable'), MagicMock()]
    assert smtp_reachable('public.example', 25) is True
    assert [c.args[0] for c in smtp_connect.call_args_list] == [(PUBLIC_IP, 25), (OTHER_PUBLIC_IP, 25)]


@pytest.mark.parametrize('host', ['a' * 64 + '.example', 'mail..example'])
def test_smtp_reachable_handles_invalid_idna_host(smtp_connect, host):
    assert resolve_public_host(host, 25) == ()
    assert smtp_reachable(host, 25) is False
    smtp_connect.assert_not_called()


@override_settings(CACHES=LOCMEM_CACHE)
def test_smtp_reachable_caches_failed_resolution():
    with patch('socket.getaddrinfo', side_effect=socket.gaierror('unknown host')) as getaddrinfo:
        assert smtp_reachable('gone.example', 25) is False
        assert smtp_reachable('gone.example', 25) is False
    getaddrinfo.assert_called_once()


@override_settings(CACHES=LOCMEM_CACHE)
def test_smtp_reachable_trusted_result_is_not_shared(dns, smtp_connect):
    assert smtp_reachable('internal.example', 25, allow_private=True) is True
    assert smtp_connect.call_args.args[0] == ('internal.example', 25)
    assert smtp_reachable('internal.example', 25) is False
    assert smtp_connect.call_count == 1


def test_only_global_smtp_may_use_private_host(event, dns, smtp_connect):
    gs = GlobalSettingsObject()
    gs.settings.set('email_vendor', 'smtp')
    gs.settings.set('smtp_host', 'internal.example')
    gs.settings.set('smtp_port', 25)

    assert isinstance(get_mail_backend(), CustomSMTPBackend)
    assert isinstance(event.get_mail_backend(), CustomSMTPBackend)
    assert isinstance(get_fallback_mail_backend(), CustomSMTPBackend)

    event.settings.set('smtp_use_custom', True)
    event.settings.set('email_vendor', 'smtp')
    event.settings.set('smtp_host', 'internal.example')
    event.settings.set('smtp_port', 25)
    smtp_connect.reset_mock()

    assert not isinstance(event.get_mail_backend(), CustomSMTPBackend)
    assert not isinstance(get_fallback_mail_backend(event=event), CustomSMTPBackend)
    smtp_connect.assert_not_called()


@override_settings(TRUST_X_FORWARDED_FOR=True)
def test_get_client_ip_uses_rightmost_xff_hop():
    req = SimpleNamespace(META={'REMOTE_ADDR': '10.0.0.1'}, headers={'x-forwarded-for': '203.0.113.9, 198.51.100.4'})
    assert get_client_ip(req) == '198.51.100.4'


def test_smtp_reachable_waits_for_system_resolver(dns, smtp_connect):
    with patch.object(http.dns_executor, 'submit') as submit:
        assert smtp_reachable('public.example', 25) is True
    submit.assert_not_called()


def store_smtp(event, host, **extra):
    values = {
        'mail_from': 'sender@example.com',
        'smtp_use_custom': True,
        'email_vendor': 'smtp',
        'smtp_host': host,
        'smtp_port': 587,
        'smtp_use_tls': True,
        **extra,
    }
    for key, value in values.items():
        event.settings.set(key, value)


def mail_form_data(host, **extra):
    data = {
        'mail_from': 'sender@example.com',
        'mail_html_renderer': 'classic',
        'smtp_use_custom': 'on',
        'email_vendor': 'smtp',
        'smtp_host': host,
        'smtp_port': '587',
        'smtp_use_tls': 'on',
        **extra,
    }
    return {f'email-{key}': value for key, value in data.items() if value is not None}


def mail_form(event, host, **extra):
    with scope(event=event):
        form = CentralMailSettingsForm(obj=event, prefix='email', data=mail_form_data(host, **extra))
        form.is_valid()
    return form


def test_mail_form_accepts_public_smtp_host(event, dns):
    assert mail_form(event, 'public.example').errors == {}


@pytest.mark.parametrize('host', ['internal.example', '127.0.0.1', '169.254.169.254', 'unknown.example'])
@pytest.mark.parametrize('tls', ['on', None])
def test_mail_form_rejects_non_public_smtp_host(event, dns, host, tls):
    assert mail_form(event, host, smtp_use_tls=tls).errors == {'smtp_host': [str(SMTP_HOST_NOT_PUBLIC)]}


def test_mail_form_keeps_unchanged_stored_smtp_host(event, dns):
    store_smtp(event, '127.0.0.1', smtp_use_tls=False)
    assert mail_form(event, '127.0.0.1', smtp_use_tls=None, mail_prefix='[Test]').errors == {}
    assert 'smtp_host' in mail_form(event, '127.0.0.1', smtp_use_tls=None, smtp_port='25').errors


@pytest.mark.parametrize('stored', [{'smtp_use_custom': False}, {'email_vendor': 'sendgrid'}])
def test_mail_form_checks_stored_smtp_host_when_enabled(event, dns, stored):
    store_smtp(event, 'internal.example', **stored)
    assert mail_form(event, 'internal.example').errors == {'smtp_host': [str(SMTP_HOST_NOT_PUBLIC)]}


def test_forced_custom_backend_applies_delivery_checks(event, dns, smtp_connect):
    store_smtp(event, 'internal.example')
    with pytest.raises(ConnectionError):
        event.get_mail_backend(force_custom=True, timeout=10)
    smtp_connect.assert_not_called()

    event.settings.set('smtp_host', 'public.example')
    with override_settings(CACHES=LOCMEM_CACHE):
        cache.set('smtp_reachable:public.example:587', False)
        assert isinstance(event.get_mail_backend(force_custom=True, timeout=10), CustomSMTPBackend)
        assert isinstance(event.get_mail_backend(), CustomSMTPBackend)


@pytest.fixture
def post_email_test(organizer_client, organizer, event, settings):
    settings.SITE_URL = 'https://testserver'
    settings.COMPRESS_ENABLED = False
    settings.COMPRESS_OFFLINE = False
    # Skip the re-authentication redirect for event settings.
    session = organizer_client.session
    session['eventyay_auth_login_time'] = int(time.time())
    session.save()
    url = reverse('eventyay_common:event.update', kwargs={'organizer': organizer.slug, 'event': event.slug})

    def post(**extra):
        data = {
            'name_0': 'Test Event',
            'slug': event.slug,
            'date_from_0': '2026-11-01',
            'date_from_1': '09:00:00',
            'date_to_0': '2026-11-03',
            'date_to_1': '18:00:00',
            'settings-timezone': 'UTC',
            'settings-locale': 'en',
            'settings-locales': ['en'],
            'header-links-TOTAL_FORMS': '0',
            'header-links-INITIAL_FORMS': '0',
            'footer-links-TOTAL_FORMS': '0',
            'footer-links-INITIAL_FORMS': '0',
            'test': '1',
            **extra,
        }
        return organizer_client.post(url, data, follow=True).content.decode()

    return post


def test_email_test_button_refuses_stored_private_host(event, dns, smtp_connect, post_email_test):
    store_smtp(event, 'internal.example')
    with patch.object(CustomSMTPBackend, 'test') as send:
        content = post_email_test(**mail_form_data('internal.example'))
    assert str(SMTP_HOST_NOT_PUBLIC) in content
    send.assert_not_called()
    smtp_connect.assert_not_called()


def test_email_test_button_uses_public_host(event, dns, smtp_connect, post_email_test):
    with patch.object(CustomSMTPBackend, 'test') as send:
        content = post_email_test(**mail_form_data('public.example'))
        assert 'Test email sent successfully.' in content
        send.assert_called_once()

        smtp_connect.side_effect = ConnectionRefusedError()
        content = post_email_test(**mail_form_data('public.example'))
        assert 'Test email could not be delivered.' in content
        send.assert_called_once()


def client_ip(forwarded_for):
    return get_client_ip(SimpleNamespace(META={'REMOTE_ADDR': '10.0.0.1'}, headers={'x-forwarded-for': forwarded_for}))


@override_settings(TRUST_X_FORWARDED_FOR=True, TRUST_CLOUDFLARE=True, TRUSTED_PROXIES=())
@pytest.mark.parametrize(
    ('forwarded_for', 'expected'),
    [
        ('198.51.100.4, 172.64.1.1', '198.51.100.4'),
        ('203.0.113.9, 198.51.100.4, 172.64.1.1', '198.51.100.4'),
        ('203.0.113.9, 2001:db8::1, 2606:4700::1', '2001:db8::1'),
        ('203.0.113.9, 198.51.100.4, ::ffff:172.64.1.1', '198.51.100.4'),
        ('203.0.113.9, 2a06:98c0:3600::103, 172.64.1.1', '2a06:98c0:3600::103'),
        ('203.0.113.9, 172.64.1.1, 198.51.100.4', '198.51.100.4'),
        ('172.64.1.1', '172.64.1.1'),
        ('203.0.113.9, unknown', 'unknown'),
    ],
)
def test_get_client_ip_behind_cloudflare(forwarded_for, expected):
    assert client_ip(forwarded_for) == expected


@override_settings(TRUST_X_FORWARDED_FOR=True, TRUST_CLOUDFLARE=False)
def test_get_client_ip_with_cloudflare_disabled():
    assert client_ip('198.51.100.4, 172.64.1.1') == '172.64.1.1'


@override_settings(
    TRUST_X_FORWARDED_FOR=True,
    TRUST_CLOUDFLARE=True,
    TRUSTED_PROXIES=(ipaddress.ip_network('10.0.0.0/8'),),
)
def test_get_client_ip_skips_trusted_proxies():
    assert client_ip('203.0.113.9, 198.51.100.4, 10.0.0.3, 10.0.0.2') == '198.51.100.4'
    assert client_ip('203.0.113.9, 198.51.100.4, 172.64.1.1, 10.0.0.2') == '198.51.100.4'
    assert client_ip('10.0.0.3, 10.0.0.2') == '10.0.0.3'
