import ipaddress
import random
import socket
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponsePermanentRedirect, HttpResponseRedirect, StreamingHttpResponse
from django.utils.http import url_has_allowed_host_and_scheme

from eventyay.consts import CLOUDFLARE_NETWORKS


SMTP_REACHABLE_CACHE_TTL_BASE = 300
SMTP_REACHABLE_CACHE_TTL_JITTER = 30
CLOUDFLARE_PROXIES = tuple(ipaddress.ip_network(network) for network in CLOUDFLARE_NETWORKS)
DNS_TIMEOUT = 5  # seconds
# Well-known NAT64 prefix (RFC 6052). Python treats it as global, but on networks with
# NAT64 it reaches the embedded IPv4 address, which can be private.
NAT64_NETWORK = ipaddress.ip_network('64:ff9b::/96')

# getaddrinfo() has no timeout of its own, so it runs in a small pool to bound how long
# a slow resolver can block the worker.
dns_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix='outbound-dns')


class ChunkBasedFileResponse(StreamingHttpResponse):
    block_size = 4096

    def __init__(self, streaming_content=(), *args, **kwargs):
        filelike = streaming_content
        streaming_content = streaming_content.chunks(self.block_size)
        super().__init__(streaming_content, *args, **kwargs)
        self['Content-Length'] = filelike.size


def parse_ip_address(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def get_client_ip(request):
    """
    Return the client IP address.

    The rightmost X-Forwarded-For hop is the one added by our own reverse proxy. Earlier
    hops can be forged by the client, so they are only used when every hop to their right
    is a trusted proxy.
    """
    ip = request.META.get('REMOTE_ADDR')
    if settings.TRUST_X_FORWARDED_FOR:
        x_forwarded_for = request.headers.get('x-forwarded-for')
        if x_forwarded_for:
            hops = [hop.strip() for hop in x_forwarded_for.split(',')]
            ip = hops.pop()
            passed_cloudflare = False
            while hops and (address := parse_ip_address(ip)):
                if not any(address in network for network in settings.TRUSTED_PROXIES):
                    # Cloudflare appends a single hop. A second Cloudflare address is the
                    # client itself, e.g. a Worker, whose own entries cannot be trusted.
                    if (
                        not settings.TRUST_CLOUDFLARE
                        or passed_cloudflare
                        or not any(address in network for network in CLOUDFLARE_PROXIES)
                    ):
                        break
                    passed_cloudflare = True
                ip = hops.pop()
    return ip


def is_public_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            address = address.ipv4_mapped
        elif address in NAT64_NETWORK:
            address = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
        elif address.sixtofour is not None:  # 2002::/16, reported as global before Python 3.12.4
            return False
        elif address.is_site_local:  # Deprecated fec0::/10, still reported as global by Python
            return False
    # is_global also excludes shared address space (100.64.0.0/10), which is_private does not cover.
    # is_reserved excludes unassigned IPv6 space such as IPv4-compatible addresses (::/96).
    return address.is_global and not address.is_multicast and not address.is_reserved


def resolve_public_host(host: str, port: int, timeout: float | None = DNS_TIMEOUT) -> tuple[str, ...]:
    """
    Resolve ``host`` and return the addresses to connect to.

    Returns an empty tuple unless the host resolves exclusively to public addresses (SSRF).
    With ``timeout=None`` the lookup waits as long as the system resolver does.
    """
    try:
        if timeout is None:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        else:
            future = dns_executor.submit(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
            try:
                infos = future.result(timeout=timeout)
            except FuturesTimeoutError:
                future.cancel()
                return ()
    except (OSError, TypeError, ValueError):
        return ()
    addresses = []
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0])
        except ValueError:
            return ()
        if not is_public_address(address):
            return ()
        if str(address) not in addresses:
            addresses.append(str(address))
    return tuple(addresses)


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


def resolve_smtp_host(host: str, port: int) -> tuple[str, ...]:
    """Public addresses of an SMTP server. A slow lookup must not disable mail delivery."""
    return resolve_public_host(host, port, timeout=None)


def pick_smtp_connection_target(host: str | None, port: int | None, *, allow_private: bool = False) -> str | None:
    """Return the socket address delivery should use, or ``None`` when unreachable."""
    if not host or not port:
        return None
    targets = (host,) if allow_private else resolve_smtp_host(host, port)
    return targets[0] if targets else None


def smtp_reachable(
    host: str | None,
    port: int | None,
    timeout: int | float | None = None,
    *,
    allow_private: bool = False,
    refresh: bool = False,
) -> bool:
    """
    Check SMTP TCP reachability and cache the result for ~5 minutes with jitter.

    Hosts on non-public addresses count as unreachable unless ``allow_private`` is set,
    which is only meant for the SMTP server configured by platform administrators.
    ``refresh`` ignores a cached result and replaces it.
    """
    if not host or not port:
        return False

    connect_timeout = timeout if timeout is not None else 5
    cache_key = f'smtp_reachable:{host}:{port}'
    if allow_private:
        # A separate key, so a trusted result never lets an untrusted caller reach the same host.
        cache_key = f'{cache_key}:allow_private'
    cached_value = None if refresh else cache.get(cache_key)
    if cached_value is not None:
        return cached_value

    reachable = False
    for target in (host,) if allow_private else resolve_smtp_host(host, port):
        try:
            with socket.create_connection((target, port), connect_timeout):
                reachable = True
                break
        except (OSError, TypeError, ValueError):
            continue

    cache_ttl = SMTP_REACHABLE_CACHE_TTL_BASE + random.randint(
        -SMTP_REACHABLE_CACHE_TTL_JITTER, SMTP_REACHABLE_CACHE_TTL_JITTER
    )
    cache.set(cache_key, reachable, timeout=cache_ttl)
    return reachable
