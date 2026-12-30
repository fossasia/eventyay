import mimetypes
import os
import uuid
from collections.abc import Mapping, Sequence
from typing import NamedTuple
from urllib.parse import urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from requests.cookies import extract_cookies_to_jar
from requests.utils import get_environ_proxies, select_proxy
from urllib3.exceptions import MaxRetryError, NewConnectionError

from django.conf import settings
from django.core.files.base import ContentFile
from django.utils.timezone import now

from eventyay.base.models.storage_model import StoredFile
from eventyay.base.operational_logging import OUTCOME_FAILURE, log_event
from eventyay.consts import SizeKey
from eventyay.helpers.http import DNS_TIMEOUT, resolve_public_host


def get_extension_from_response(response):
    content_type = response.headers.get("Content-Type")
    if not content_type:
        return
    content_type = content_type.split(";")[0].strip()
    extension = mimetypes.guess_extension(content_type)
    ext_whitelist = (
        ".png",
        ".jpg",
        ".gif",
        ".jpeg",
        ".webp",
    )
    if extension in ext_whitelist:
        return content_type, extension
    return None, None


def find_data(html, key):
    elements = html.select(f'meta[property="{key}"], meta[name="{key}"]')
    if elements:
        return elements[0].attrs.get("content")


def store_image(response, event):  # TODO deduplicate
    content_type, extension = get_extension_from_response(response)
    if not extension:
        return

    max_size = settings.MAX_SIZE_CONFIG[SizeKey.UPLOAD_SIZE_OTHER]
    if not len(response.content) < max_size:
        return

    uid = uuid.uuid4()
    filename = f"{uid}{extension}"
    stored_file = StoredFile.objects.create(
        id=uid,
        event=event,
        date=now(),
        filename=filename,
        type=content_type,
        public=True,
        source_url=response.url[:254],
    )
    stored_file.file.save(filename, ContentFile(response.content))
    return stored_file.file.url


MAX_PREVIEW_REDIRECTS = 3
MAX_OUTBOUND_REDIRECTS = 5
PREVIEW_DNS_TIMEOUT = DNS_TIMEOUT
PREVIEW_HTTP_TIMEOUT = 10  # seconds


def resolve_public_addresses(url: str) -> tuple[str, ...]:
    """
    Resolve the host of an http(s) URL and return the addresses to connect to.

    Link previews are fetched server-side for any URL posted in chat, so the URL is
    refused (empty tuple) unless its host resolves exclusively to public addresses (SSRF).
    """
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        return ()
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        return ()
    return resolve_public_host(
        parsed.hostname,
        port or (443 if parsed.scheme == 'https' else 80),
        timeout=PREVIEW_DNS_TIMEOUT,
    )


class PinnedAddressAdapter(HTTPAdapter):
    """
    Connect to an already validated address instead of resolving the hostname again,
    so the target cannot change between the check and the request (DNS rebinding).
    The original hostname is still used for the Host header, SNI and certificate checks.
    """

    def __init__(self, address: str):
        self.address = address
        super().__init__(max_retries=0)

    def proxy_manager_for(self, proxy, **proxy_kwargs):
        # Keep the TLS hostname checks when the validated address is reached through a proxy.
        manager = super().proxy_manager_for(proxy, **proxy_kwargs)
        for key in ('server_hostname', 'assert_hostname'):
            if key in self.poolmanager.connection_pool_kw:
                manager.connection_pool_kw[key] = self.poolmanager.connection_pool_kw[key]
        return manager

    def send(self, request, **kwargs):
        parsed = urlparse(request.url)
        netloc = f'[{self.address}]' if ':' in self.address else self.address
        if parsed.port:
            netloc = f'{netloc}:{parsed.port}'
        if parsed.scheme == 'https':
            self.poolmanager.connection_pool_kw['server_hostname'] = parsed.hostname
            self.poolmanager.connection_pool_kw['assert_hostname'] = parsed.hostname
        # Send a copy so the session still sees the original URL (cookies, redirects).
        pinned = request.copy()
        pinned.url = urlunparse(parsed._replace(netloc=netloc))
        pinned.headers['Host'] = parsed.netloc.rpartition('@')[2]
        response = super().send(pinned, **kwargs)
        response.url = request.url
        response.request = request
        return response


def normalize_url(url: str) -> str | None:
    """
    Return the URL as Requests will send it (e.g. IDNA-encoded hostname), so the
    hostname that is validated is the same one that is requested.
    """
    try:
        return requests.Request('GET', url).prepare().url
    except (requests.RequestException, ValueError):
        return None


def connection_not_established(error: requests.ConnectionError) -> bool:
    """Whether the request failed before a connection was made, so nothing was sent."""
    if isinstance(error, requests.ConnectTimeout):
        return True
    reason = error.args[0] if error.args else None
    return isinstance(reason, MaxRetryError) and isinstance(reason.reason, NewConnectionError)


def send_pinned(
    session: requests.Session,
    request: requests.PreparedRequest,
    addresses: Sequence[str],
    timeout: float | tuple[float, float],
    verify: bool | str = True,
    proxies: Mapping[str, str] | None = None,
) -> requests.Response:
    """
    Send ``request`` to the validated addresses, trying the next one if a connection fails.

    The request is sent through the adapter directly, not ``Session.send``: even with
    ``allow_redirects=False`` and ``stream=True``, ``Session.send`` reads the whole body
    of a redirect response, which would bypass the size limit in ``read_limited``.
    Redirects are not followed. Session cookies are still sent and updated.
    Requests other than GET/HEAD only move on to the next address if no connection
    could be made, so they are never sent twice.
    """
    last_error = None
    for address in addresses:
        adapter = PinnedAddressAdapter(address)
        # Mounted so that closing the session also closes the adapter's connections.
        session.mount('http://', adapter)
        session.mount('https://', adapter)
        try:
            response = adapter.send(request, stream=True, timeout=timeout, verify=verify, proxies=proxies)
        except requests.ConnectionError as error:
            # A POST may already have been processed if the connection broke after it was
            # sent, so it is only sent to the next address if it never left this one.
            if request.method not in ('GET', 'HEAD') and not connection_not_established(error):
                raise
            last_error = error
            continue
        extract_cookies_to_jar(session.cookies, request, response.raw)
        return response
    raise last_error


def fetch_pinned(session: requests.Session, url: str, addresses: Sequence[str]) -> requests.Response:
    """Request ``url`` with GET at the validated addresses (see ``send_pinned``)."""
    request = session.prepare_request(requests.Request('GET', url))  # TODO: user agent
    return send_pinned(session, request, addresses, PREVIEW_HTTP_TIMEOUT)


def safe_outbound_request(
    method: str,
    url: str,
    *,
    timeout: float | tuple[float, float],
    json: Mapping | None = None,
    verify: bool = True,
    allow_redirects: bool = False,
) -> requests.Response:
    """
    Send a request to a user-supplied URL and return the response with its body loaded.

    Every hop, including redirects, is checked with ``resolve_public_addresses`` and
    requested at exactly the validated addresses. A proxy configured in the environment
    is asked for that same address, so it cannot resolve the hostname to another one.
    Raises ``requests.RequestException`` if a hop is refused.
    """
    if verify is True:
        verify = os.environ.get('REQUESTS_CA_BUNDLE') or os.environ.get('CURL_CA_BUNDLE') or verify
    with requests.Session() as session:
        session.trust_env = False
        authorization = None
        for _ in range(MAX_OUTBOUND_REDIRECTS + 1):
            url = normalize_url(url)
            addresses = resolve_public_addresses(url) if url else ()
            if not addresses:
                raise requests.RequestException('Blocked outbound target: host is not public or cannot be resolved')
            request = session.prepare_request(requests.Request(method, url, json=json))
            if authorization and 'Authorization' not in request.headers:
                request.headers['Authorization'] = authorization
            # Selected for the original URL, so that NO_PROXY entries match the hostname.
            proxy = select_proxy(url, get_environ_proxies(url))
            proxies = {'all': proxy} if proxy else None
            with send_pinned(session, request, addresses, timeout, verify=verify, proxies=proxies) as response:
                if not (allow_redirects and response.is_redirect):
                    # Load the body now: the connections are closed when leaving the session.
                    response.content
                    return response
                try:
                    redirect_url = urljoin(url, session.get_redirect_target(response))
                    if session.should_strip_auth(url, redirect_url):
                        authorization = None
                    else:
                        authorization = request.headers.get('Authorization')
                except ValueError as error:
                    raise requests.RequestException(
                        'Blocked outbound target: host is not public or cannot be resolved'
                    ) from error
                url = redirect_url
                session.rebuild_method(request, response)
                if request.method != method.upper():
                    method, json = request.method, None
    raise requests.TooManyRedirects(f'Exceeded {MAX_OUTBOUND_REDIRECTS} redirects')


class PreviewResponse(NamedTuple):
    url: str
    headers: Mapping[str, str]
    content: bytes


def read_limited(response: requests.Response, limit: int) -> bytes | None:
    """Read at most ``limit`` bytes of the body; ``None`` if it is larger."""
    content_length = response.headers.get('Content-Length', '')
    if content_length.isdigit() and int(content_length) > limit:
        return None
    content = bytearray()
    for chunk in response.iter_content(chunk_size=64 * 1024):
        content += chunk
        if len(content) > limit:
            return None
    return bytes(content)


def retrieve_url(url) -> PreviewResponse | None:
    """
    Fetch a URL for a link preview.

    Every hop, including redirects, is resolved and checked with
    ``resolve_public_addresses`` and then requested at exactly those addresses.
    One session is used for all hops so cookies set before a redirect are kept.
    The body is streamed and refused once it exceeds the upload size limit.
    """
    with requests.Session() as session:
        # Environment proxies would connect by hostname and bypass the pinned address.
        session.trust_env = False
        for _ in range(MAX_PREVIEW_REDIRECTS + 1):
            url = normalize_url(url)
            addresses = resolve_public_addresses(url) if url else ()
            if not addresses:
                log_event('video', 'connection.get', OUTCOME_FAILURE, error_code='blocked_url', backend='preview')
                return None
            try:
                response = fetch_pinned(session, url, addresses)
            except requests.RequestException:
                log_event('video', 'connection.get', OUTCOME_FAILURE, error_code='request_error', backend='preview')
                return None
            if not response.is_redirect:
                break
            response.close()
            url = urljoin(url, session.get_redirect_target(response))
        else:
            log_event('video', 'connection.get', OUTCOME_FAILURE, error_code='too_many_redirects', backend='preview')
            return None
        with response:
            if response.status_code != 200:
                if response.status_code >= 500:
                    log_event(
                        'video',
                        'connection.get',
                        OUTCOME_FAILURE,
                        error_code='http_error',
                        status=response.status_code,
                        backend='preview',
                    )
                return None
            try:
                content = read_limited(response, settings.MAX_SIZE_CONFIG[SizeKey.UPLOAD_SIZE_OTHER])
            except requests.RequestException:
                log_event('video', 'connection.get', OUTCOME_FAILURE, error_code='request_error', backend='preview')
                return None
            if content is None:
                log_event('video', 'connection.get', OUTCOME_FAILURE, error_code='too_large', backend='preview')
                return None
            return PreviewResponse(url=response.url, headers=response.headers, content=content)


def fetch_preview_data(url, event):
    """
    Fetches data from an external URL, and handles social media tags or their fallbacks,
    if any. If the URL refers to an image or the social tags include a preview image,
    the image is prefetched.

    The response format is a dictionary, including these keys (all optional):

    - url: Extracted from og:url, falling back to the original URL
    - title: Extracted from og:title, falling back to <title>
    - description: Extracted from og:description, falling back to description
    - format: Extracted from twitter:card, one of "summary", "summary_large_image", "app", or "player"
    - image: a URL, extracted and cached from og:image
    - video: a video URL, extracted from og:video
    """

    response = retrieve_url(url)
    if not response:
        return
    content_type = response.headers.get("Content-Type", "text/html")  # Assume HTML

    if "image/" in content_type:
        image_url = store_image(response, event)
        if image_url:  # We don't store huge images
            return {"image": image_url}

    elif "text/html" in content_type:
        text = response.content.decode()
        header_end = text.find("</head>")
        if not header_end:  # Avoid parsing huge HTML docs for now
            return
        try:
            html = BeautifulSoup(text[: header_end + 7], "html.parser")
        except Exception:  # Ignore faulty websites
            return

        result = {}
        title = find_data(html, "og:title") or find_data(html, "title")
        if not title and html.find("title"):
            title = html.find("title").text
        if title:
            result["title"] = title
        result["description"] = find_data(html, "og:description") or find_data(
            html, "description"
        )
        result["format"] = find_data(html, "twitter:card")
        result["video"] = find_data(html, "og:video")
        result["site_name"] = find_data(html, "og:site-name")

        result = {key: value for key, value in result.items() if value}

        image = find_data(html, "og:image")
        if image:
            response = retrieve_url(image)
            if response:
                image_url = store_image(response, event)
                if image_url:  # We don't store huge images
                    result["image"] = image_url

        if result:
            result["url"] = find_data(html, "og:url") or url

        return result or None
