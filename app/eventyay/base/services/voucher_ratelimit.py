"""
Rate limit for failed voucher attempts.

Failed lookups (unknown voucher codes, oversized codes and gift card secrets entered as a voucher) are
counted per client IP and event. Once a client has failed ``VOUCHER_FAILURE_LIMIT`` times within
``VOUCHER_FAILURE_WINDOW`` seconds, further attempts get a 429 response until the window ends.
Successful redemptions are never counted.

The counter key is computed in the view, where the request is available, and passed to the cart tasks
so that a failure is recorded when the task fails, even if nobody polls the task result.
"""

import hashlib

from django.core.cache import cache
from django.http import HttpResponse, JsonResponse
from django.template.loader import get_template
from django.utils.translation import gettext as _

from eventyay.helpers.http import get_client_ip


VOUCHER_FAILURE_LIMIT = 10
VOUCHER_FAILURE_WINDOW = 300


def voucher_failure_key(request):
    client_ip = get_client_ip(request)
    if not client_ip:
        return None
    ip_hash = hashlib.sha256(client_ip.strip().encode()).hexdigest()
    return f'voucher_failures:{request.event.pk}:{ip_hash}'


def voucher_attempts_blocked(request) -> bool:
    key = voucher_failure_key(request)
    if key is None:
        return False
    return (cache.get(key) or 0) >= VOUCHER_FAILURE_LIMIT


def record_voucher_failure(key) -> None:
    if key is None:
        return
    # add() only sets the key if it does not exist, so the window starts at the first failure.
    cache.add(key, 0, VOUCHER_FAILURE_WINDOW)
    try:
        cache.incr(key)
    except ValueError:
        # The key expired between add() and incr().
        cache.set(key, 1, VOUCHER_FAILURE_WINDOW)


def voucher_rate_limited_response(request):
    message = _('Too many invalid voucher codes were entered. Please wait 5 minutes before you try again.')
    if 'ajax' in request.GET or 'ajax' in request.POST:
        response = JsonResponse({'ready': True, 'success': False, 'message': message}, status=429)
    else:
        body = get_template('429.html').render({'message': message}, request)
        response = HttpResponse(body, status=429)
    response['Retry-After'] = str(VOUCHER_FAILURE_WINDOW)
    return response
