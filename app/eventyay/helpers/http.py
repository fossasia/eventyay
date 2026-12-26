import ipaddress
import random
import socket
from urllib.parse import urlparse

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponsePermanentRedirect, HttpResponseRedirect, StreamingHttpResponse
from django.utils.http import url_has_allowed_host_and_scheme


SMTP_REACHABLE_CACHE_TTL_BASE = 300
SMTP_REACHABLE_CACHE_TTL_JITTER = 30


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


def is_public_host(host: str | None) -> bool:
    if not host:
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved or addr.is_multicast:
            return False
    return bool(infos)


def is_public_url(url: str | None) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https'):
        return False
    return is_public_host(parsed.hostname)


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

    try:
        infos = socket.getaddrinfo(host, port)
        for info in infos:
            addr = ipaddress.ip_address(info[4][0])
            if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved or addr.is_multicast:
                return False
        with socket.create_connection((host, port), connect_timeout):
            reachable = True
    except (OSError, TypeError, ValueError):
        reachable = False

    cache_ttl = SMTP_REACHABLE_CACHE_TTL_BASE + random.randint(
        -SMTP_REACHABLE_CACHE_TTL_JITTER, SMTP_REACHABLE_CACHE_TTL_JITTER
    )
    cache.set(cache_key, reachable, timeout=cache_ttl)
    return reachable
