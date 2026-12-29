import ipaddress
import random
import socket
import sys
from urllib.parse import urljoin, urlparse

import requests
from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponsePermanentRedirect, HttpResponseRedirect, StreamingHttpResponse
from django.utils.http import url_has_allowed_host_and_scheme
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError
from urllib3.util import connection as urllib3_connection


SMTP_REACHABLE_CACHE_TTL_BASE = 300
SMTP_REACHABLE_CACHE_TTL_JITTER = 30
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}


class ChunkBasedFileResponse(StreamingHttpResponse):
    block_size = 4096

    def __init__(self, streaming_content=(), *args, **kwargs):
        filelike = streaming_content
        streaming_content = streaming_content.chunks(self.block_size)
        super().__init__(streaming_content, *args, **kwargs)
        self['Content-Length'] = filelike.size


def get_client_ip(request):
    ip = request.META.get('REMOTE_ADDR')
    if settings.TRUST_X_FORWARDED_FOR:
        x_forwarded_for = request.headers.get('x-forwarded-for')
        if x_forwarded_for:
            ip = x_forwarded_for.split(',')[-1].strip()
    return ip


def _is_public_ip(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
    )


def resolve_public_host(host: str | None, port: int | None = None) -> list[str]:
    if not host:
        return []
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return []
    vetted: list[str] = []
    for info in infos:
        ip_str = info[4][0]
        if not _is_public_ip(ip_str):
            return []
        if ip_str not in vetted:
            vetted.append(ip_str)
    return vetted


def is_public_host(host: str | None) -> bool:
    return bool(resolve_public_host(host))


def is_public_url(url: str | None) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https'):
        return False
    return is_public_host(parsed.hostname)


class _PinnedPublicConnectionMixin:
    def _new_conn(self) -> socket.socket:
        vetted_ips = resolve_public_host(self._dns_host, self.port)
        if not vetted_ips:
            raise NewConnectionError(self, f'Blocked non-public outbound target: {self._dns_host}')

        last_error: OSError | None = None
        for ip in vetted_ips:
            try:
                sock = urllib3_connection.create_connection(
                    (ip, self.port),
                    self.timeout,
                    source_address=self.source_address,
                    socket_options=self.socket_options,
                )
                sys.audit('http.client.connect', self, self.host, self.port)
                return sock
            except socket.timeout as e:
                raise ConnectTimeoutError(
                    self,
                    f'Connection to {self.host} timed out. (connect timeout={self.timeout})',
                ) from e
            except OSError as e:
                last_error = e

        raise NewConnectionError(self, f'Failed to establish a new connection: {last_error}')


class _SafeHTTPConnection(_PinnedPublicConnectionMixin, HTTPConnection):
    pass


class _SafeHTTPSConnection(_PinnedPublicConnectionMixin, HTTPSConnection):
    pass


class _SafeHTTPConnectionPool(HTTPConnectionPool):
    ConnectionCls = _SafeHTTPConnection


class _SafeHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = _SafeHTTPSConnection


class _SafeOutboundHTTPAdapter(HTTPAdapter):
    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
        super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            'http': _SafeHTTPConnectionPool,
            'https': _SafeHTTPSConnectionPool,
        }


def safe_outbound_request(
    method: str,
    url: str,
    *,
    allow_redirects: bool = False,
    max_redirects: int = 5,
    **kwargs,
) -> requests.Response:
    current_url = url
    current_method = method.upper()
    request_kwargs = dict(kwargs)

    with requests.Session() as session:
        adapter = _SafeOutboundHTTPAdapter()
        session.mount('http://', adapter)
        session.mount('https://', adapter)

        for hop in range(max_redirects + 1):
            parsed = urlparse(current_url)
            if parsed.scheme not in ('http', 'https') or not parsed.hostname:
                raise requests.RequestException('Blocked non-public outbound target')
            if not resolve_public_host(parsed.hostname, parsed.port):
                raise requests.RequestException('Blocked non-public outbound target')

            response = session.request(current_method, current_url, allow_redirects=False, **request_kwargs)
            if not allow_redirects or response.status_code not in _REDIRECT_STATUSES:
                return response

            location = response.headers.get('location')
            if not location:
                return response
            if hop >= max_redirects:
                response.close()
                raise requests.TooManyRedirects(f'Exceeded {max_redirects} redirects', response=response)

            response.close()
            current_url = urljoin(current_url, location)
            if response.status_code == 303 or (
                response.status_code in (301, 302) and current_method not in ('GET', 'HEAD')
            ):
                current_method = 'GET'
                request_kwargs.pop('data', None)
                request_kwargs.pop('json', None)

        raise requests.TooManyRedirects(f'Exceeded {max_redirects} redirects')


def redirect_to_url(to, permanent=False):
    redirect_class = HttpResponsePermanentRedirect if permanent else HttpResponseRedirect
    return redirect_class(to)


def redirect_to_local_url(
    target: str, *, permanent: bool = False
) -> HttpResponseRedirect | HttpResponsePermanentRedirect:
    if (
        not target.startswith('/')
        or target.startswith('//')
        or not url_has_allowed_host_and_scheme(target, allowed_hosts=None)
    ):
        return HttpResponseRedirect('/')
    if permanent:
        return HttpResponsePermanentRedirect(target)
    return HttpResponseRedirect(target)


def smtp_reachable(host: str | None, port: int | None, timeout: int | float | None = None) -> bool:
    """Check SMTP TCP reachability and cache the result for ~5 minutes with jitter."""
    if not host or not port:
        return False

    connect_timeout = timeout if timeout is not None else 5
    cache_key = f'smtp_reachable:{host}:{port}'
    cached_value = cache.get(cache_key)
    if cached_value is not None:
        return cached_value

    vetted_ips = resolve_public_host(host, port)
    if not vetted_ips:
        return False

    reachable = False
    for ip in vetted_ips:
        try:
            with socket.create_connection((ip, port), connect_timeout):
                reachable = True
                break
        except (OSError, TypeError, ValueError):
            continue

    cache_ttl = SMTP_REACHABLE_CACHE_TTL_BASE + random.randint(
        -SMTP_REACHABLE_CACHE_TTL_JITTER, SMTP_REACHABLE_CACHE_TTL_JITTER
    )
    cache.set(cache_key, reachable, timeout=cache_ttl)
    return reachable
