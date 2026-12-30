import hashlib
import json
import logging
import secrets
from functools import partial
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.utils.decorators import method_decorator
from django.utils.html import escape
from django.utils.translation import gettext_lazy as _
from django.views.generic import View

from eventyay.base.operational_logging import OUTCOME_FAILURE, log_event
from eventyay.base.services.cart import CartError
from eventyay.base.signals import validate_cart
from eventyay.base.views.tasks import AsyncAction
from eventyay.common.views.helpers import build_login_url_with_next
from eventyay.multidomain.urlreverse import eventreverse
from eventyay.presale.checkoutflow import get_checkout_flow
from eventyay.presale.views import (
    allow_frame_if_namespaced,
    cart_exists,
    get_cart,
    iframe_entry_view_wrapper,
)

logger = logging.getLogger(__name__)

# Matches Celery's default result expiry.
CHECKOUT_TASK_TIMEOUT = 24 * 60 * 60
CHECKOUT_TASK_OWNER_SESSION_KEY = '_checkout_task_owner'


def checkout_task_owner(request: HttpRequest) -> str:
    owner = request.session.get(CHECKOUT_TASK_OWNER_SESSION_KEY)
    if not owner:
        if not request.session.session_key:
            request.session.create()
        owner = secrets.token_hex(16)
        request.session[CHECKOUT_TASK_OWNER_SESSION_KEY] = owner
        request.session.modified = True
    return owner


def checkout_task_cache_key(request: HttpRequest, cart_namespace: str, step: str, task_id: str) -> str:
    owner = json.dumps([checkout_task_owner(request), request.event.pk, cart_namespace, step, task_id])
    return f'checkout_task:{hashlib.sha256(owner.encode()).hexdigest()}'


def remember_checkout_task(request: HttpRequest, cart_namespace: str, step: str, task_id: str) -> None:
    # Stored per task in the cache: concurrent requests rewrite the whole session and could drop the ID,
    # and the cart session is replaced as soon as the order succeeds.
    if not settings.HAS_CELERY:
        return
    checkout_task_owner(request)
    cache.set(checkout_task_cache_key(request, cart_namespace, step, task_id), True, CHECKOUT_TASK_TIMEOUT)


def is_checkout_task(request: HttpRequest, cart_namespace: str, step: str | None) -> bool:
    task_id = request.GET.get('async_id', '')
    return (
        request.method == 'GET'
        and settings.HAS_CELERY
        and bool(step)
        and 0 < len(task_id) <= 64
        and cache.get(checkout_task_cache_key(request, cart_namespace, step, task_id)) is True
    )


@method_decorator((allow_frame_if_namespaced, iframe_entry_view_wrapper), 'dispatch')
class CheckoutView(View):
    def get_index_url(self, request):
        kwargs = {}
        if 'cart_namespace' in self.kwargs:
            kwargs['cart_namespace'] = self.kwargs['cart_namespace']
        return eventreverse(self.request.event, 'presale:event.index', kwargs=kwargs) + '?require_cookie=true'

    def dispatch(self, request, *args, **kwargs):
        self.request = request

        cart_namespace = kwargs.get('cart_namespace') or ''
        is_async_poll = is_checkout_task(request, cart_namespace, kwargs.get('step'))
        self.rejected_async_poll = (
            not is_async_poll and request.method == 'GET' and settings.HAS_CELERY and 'async_id' in request.GET
        )
        if not cart_exists(request) and not is_async_poll:
            messages.error(request, _('Your cart is empty'))
            log_event('tickets', 'checkout.cart_empty', OUTCOME_FAILURE, error_code='cart_empty', event_id=request.event.pk)
            return self.redirect(self.get_index_url(self.request))

        if not request.event.presale_is_running:
            messages.error(request, _('The presale for this event is over or has not yet started.'))
            log_event('tickets', 'checkout.presale_closed', OUTCOME_FAILURE, error_code='presale_closed', event_id=request.event.pk)
            return self.redirect(self.get_index_url(self.request))

        if request.event.settings.require_registered_account_for_tickets and not request.user.is_authenticated:
            storage = messages.get_messages(request)
            has_success = False
            other_messages = []
            for msg in storage:
                if msg.level == messages.SUCCESS:
                    has_success = True
                else:
                    other_messages.append((msg.level, str(msg)))
            storage.used = True
            for level, text in other_messages:
                messages.add_message(request, level, text)
            if has_success:
                request.session['pending_cart_success'] = True
            messages.info(request, _('Please log in to complete your order.'))
            logger.info('Redirecting to login as require_registered_account_for_tickets is enabled.')
            login_url = build_login_url_with_next(request.get_full_path())
            # The login page sends X-Frame-Options: DENY. Redirecting there from the
            # widget iframe leaves a blank popup; serve a framable interstitial instead.
            # Only trust iframe_session on namespaced widget carts so a prior ?iframe=1
            # visit cannot change ordinary (unframed) checkout login redirects.
            if 'iframe' in request.GET or (
                request.session.get('iframe_session') and kwargs.get('cart_namespace')
            ):
                login_label = _('Log in')
                message = _('Please log in to complete your order.')
                html = (
                    '<!DOCTYPE html><html><head><meta charset="utf-8">'
                    '<meta name="viewport" content="width=device-width, initial-scale=1">'
                    '<title>%(title)s</title>'
                    '<style>body{font-family:sans-serif;display:flex;align-items:center;'
                    'justify-content:center;min-height:100vh;margin:0;padding:1.5rem;'
                    'text-align:center;color:#222}'
                    'a{display:inline-block;margin-top:1rem;padding:.75rem 1.25rem;'
                    'background:#2185d0;color:#fff;text-decoration:none;border-radius:4px}'
                    '</style></head><body><div><p>%(message)s</p>'
                    '<p><a href="%(url)s" target="_blank" rel="noopener">%(label)s</a></p>'
                    '</div></body></html>'
                ) % {
                    'title': escape(str(login_label)),
                    'message': escape(str(message)),
                    'url': escape(login_url),
                    'label': escape(str(login_label)),
                }
                resp = HttpResponse(html)
                resp.xframe_options_exempt = True
                return resp
            return redirect(login_url)

        if request.session.pop('pending_cart_success', False):
            messages.success(request, _('The products have been successfully added to your cart.'))

        cart_error = None
        try:
            validate_cart.send(sender=self.request.event, positions=get_cart(request))
        except CartError as e:
            cart_error = e

        flow = request._checkout_flow = get_checkout_flow(self.request.event)
        if is_async_poll:
            is_async_poll = any(
                s.identifier == kwargs['step'] and isinstance(s, AsyncAction) and s.is_applicable(request) for s in flow
            )
        previous_step = None
        for step in flow:
            if not step.is_applicable(request):
                continue
            if step.requires_valid_cart and cart_error:
                messages.error(request, str(cart_error))
                log_event('tickets', 'checkout.cart_invalid', OUTCOME_FAILURE, error_code='cart_invalid', event_id=request.event.pk)
                new_url = previous_step.get_step_url(request) if previous_step else self.get_index_url(request)
                return self.redirect(new_url)

            if 'step' not in kwargs:
                logger.debug('Redirecting to first checkout step.')
                return self.redirect(step.get_step_url(request))
            is_selected = step.identifier == kwargs.get('step', '')
            if (
                not is_async_poll
                and not is_selected
                and not step.is_completed(request, warn=not is_selected)
            ):
                logger.debug('Redirecting because previous checkout steps are not completed.')
                return self.redirect(step.get_step_url(request))
            if is_selected:
                if request.method.lower() in self.http_method_names:
                    handler = getattr(step, request.method.lower(), self.http_method_not_allowed)
                else:
                    handler = self.http_method_not_allowed
                if isinstance(step, AsyncAction):
                    if self.rejected_async_poll:
                        return self.redirect(step.get_step_url(request))
                    step.on_task_started = partial(remember_checkout_task, request, cart_namespace, step.identifier)
                logger.debug('Dispatching to step handler %s.', handler)
                return handler(request)
            else:
                previous_step = step
                step.c_is_before = True
                step.c_resolved_url = step.get_step_url(request)
        logger.warning('No matching step found in checkout flow.')
        log_event('tickets', 'checkout.step_missing', OUTCOME_FAILURE, error_code='step_missing', event_id=request.event.pk)
        raise Http404()

    def redirect(self, url):
        if 'cart_id' in self.request.GET:
            url += ('&' if '?' in url else '?') + 'cart_id=' + quote(self.request.GET.get('cart_id'))
        if self.rejected_async_poll and 'ajax' in self.request.GET:
            return JsonResponse({'ready': True, 'success': False, 'redirect': url})
        return redirect(url)
