import logging
import warnings
from importlib import import_module
from urllib.parse import urljoin

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError
from django.http import Http404, HttpRequest
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import resolve
from django.utils.translation import gettext_lazy as _
from django.views.defaults import permission_denied
from django_scopes import scope
from redis.exceptions import RedisError

from eventyay.base.middleware import LocaleMiddleware
from eventyay.base.models import Event, GlobalPluginConfig, Organizer
from eventyay.multidomain.urlreverse import (
    get_event_domain,
    get_organizer_domain,
)
from eventyay.presale.event_orders import allows_public_order_history, buyer_order_preview, buyer_orders
from eventyay.presale.signals import (
    process_request,
    process_response,
    question_form_fields,
)
SessionStore = import_module(settings.SESSION_ENGINE).SessionStore
logger = logging.getLogger(__name__)


def can_access_ticket_shop(request: HttpRequest) -> bool:
    if request.event.live:
        return True

    can_access = (
        request.user.is_authenticated
        and request.user.has_event_permission(request.organizer, request.event, request=request)
    )
    if not can_access and 'eventyay_event_access_{}'.format(request.event.pk) in request.session:
        parent_session_key = request.session.get('eventyay_event_access_{}'.format(request.event.pk))
        sparent = SessionStore(parent_session_key)
        try:
            parentdata = sparent.load()
        except (DatabaseError, RedisError) as exc:
            logger.debug(
                'Failed to load parent session for event access check',
                extra={'event': request.event.pk, 'parent_session_key': parent_session_key},
                exc_info=exc,
            )
        else:
            can_access = 'event_access' in parentdata
    return can_access


@scope(organizer=None)
def _detect_event(request, require_live=True, require_plugin=None):
    if hasattr(request, '_event_detected'):
        return

    db = 'default'
    if request.method == 'GET':
        db = settings.DATABASE_REPLICA

    url = resolve(request.path_info)

    try:
        if hasattr(request, 'event_domain'):
            # We are on an event's custom domain
            pass
        elif hasattr(request, 'organizer_domain'):
            # We are on an organizer's custom domain
            if 'organizer' in url.kwargs and url.kwargs['organizer']:
                if url.kwargs['organizer'] != request.organizer.slug:
                    raise Http404(_('The selected event was not found.'))
                path = '/' + request.get_full_path().split('/', 2)[-1]
                return redirect(path)

            request.event = request.organizer.events.using(db).get(
                slug=url.kwargs['event'],
                organizer=request.organizer,
            )
            request.organizer = request.organizer

            # If this event has a custom domain, send the user there
            domain = get_event_domain(request.event)
            if domain:
                if request.port and request.port not in (80, 443):
                    domain = '%s:%d' % (domain, request.port)
                path = request.get_full_path().split('/', 2)[-1]
                r = redirect(urljoin('%s://%s' % (request.scheme, domain), path))
                r['Access-Control-Allow-Origin'] = '*'
                return r
        else:
            # We are on our main domain
            if 'event' in url.kwargs and 'organizer' in url.kwargs:
                request.event = (
                    Event.objects.select_related('organizer')
                    .using(db)
                    .get(
                        slug=url.kwargs['event'],
                        organizer__slug=url.kwargs['organizer'],
                    )
                )
                request.organizer = request.event.organizer

                domain = get_event_domain(request.event)
                if domain:
                    if request.port and request.port not in (80, 443):
                        domain = '%s:%d' % (domain, request.port)
                    path = request.get_full_path().split('/', 3)[-1]
                    r = redirect(urljoin('%s://%s' % (request.scheme, domain), path))
                    r['Access-Control-Allow-Origin'] = '*'
                    return r
            elif 'organizer' in url.kwargs:
                request.organizer = Organizer.objects.using(db).get(slug=url.kwargs['organizer'])
            else:
                raise Http404()

            domain = get_organizer_domain(request.organizer)
            if domain:
                if request.port and request.port not in (80, 443):
                    domain = '%s:%d' % (domain, request.port)
                path = request.get_full_path().split('/', 2)[-1]
                r = redirect(urljoin('%s://%s' % (request.scheme, domain), path))
                r['Access-Control-Allow-Origin'] = '*'
                return r
        if hasattr(request, 'event'):
            LocaleMiddleware(NotImplementedError).process_request(request)

            shop_accessible = not require_live or url.url_name == 'event.auth' or can_access_ticket_shop(request)
            tickets_visible = request.event.user_can_view_tickets(request.user, request=request)
            request.read_only_order_history = False
            if (
                (not shop_accessible or not tickets_visible)
                and request.method in ('GET', 'HEAD')
                and url.url_name in ('event.order', 'event.order.list')
                and allows_public_order_history(request.event)
            ):
                if url.url_name == 'event.order':
                    request.read_only_order_history = buyer_orders(request, request.event).filter(
                        code=url.kwargs['order'],
                    ).exists()
                else:
                    request.read_only_order_history = bool(buyer_order_preview(request, request.event))

            if not shop_accessible and not request.read_only_order_history:
                raise Http404(_('The selected ticket shop is currently not available.'))

            if not tickets_visible and not request.read_only_order_history:
                blocked_prefixes = (
                    'event.cart',
                    'event.checkout',
                    'event.order',
                    'event.payment',
                    'event.redeem',
                    'event.waitinglist',
                    'event.seatingplan',
                    'event.widget',
                )
                if url.url_name and url.url_name.startswith(blocked_prefixes):
                    return permission_denied(
                        request,
                        PermissionDenied(_('The selected ticket shop is currently not available.')),
                    )

            if require_plugin:
                is_core = any(require_plugin.startswith(m) for m in settings.CORE_MODULES)
                if not is_core:
                    if require_plugin in GlobalPluginConfig.get_disabled_modules():
                        raise Http404(_('This feature is not enabled.'))
                    if require_plugin not in GlobalPluginConfig.get_platform_managed_modules():
                        if require_plugin not in request.event.get_plugins():
                            raise Http404(_('This feature is not enabled.'))

            for receiver, response in process_request.send(request.event, request=request):
                if response:
                    return response

    except Event.DoesNotExist:
        try:
            if hasattr(request, 'organizer_domain'):
                event = request.organizer.events.get(
                    slug__iexact=url.kwargs['event'],
                    organizer=request.organizer,
                )
                pathparts = request.get_full_path().split('/')
                pathparts[1] = event.slug
                return redirect('/'.join(pathparts))
            else:
                if 'event' in url.kwargs and 'organizer' in url.kwargs:
                    event = Event.objects.select_related('organizer').get(
                        slug__iexact=url.kwargs['event'],
                        organizer__slug__iexact=url.kwargs['organizer'],
                    )
                    pathparts = request.get_full_path().split('/')
                    pathparts[1] = event.organizer.slug
                    pathparts[2] = event.slug
                    return redirect('/'.join(pathparts))
        except Event.DoesNotExist:
            raise Http404(_('The selected event was not found.'))
        raise Http404(_('The selected event was not found.'))
    except Organizer.DoesNotExist:
        if 'organizer' in url.kwargs:
            try:
                organizer = Organizer.objects.get(slug__iexact=url.kwargs['organizer'])
            except Organizer.DoesNotExist:
                raise Http404(_('The selected organizer was not found.'))
            pathparts = request.get_full_path().split('/')
            pathparts[1] = organizer.slug
            return redirect('/'.join(pathparts))
        raise Http404(_('The selected organizer was not found.'))

    request._event_detected = True


def _event_view(function=None, require_live=True, require_plugin=None):
    def event_view_wrapper(func, require_live=require_live):
        def wrap(request, *args, **kwargs):
            ret = _detect_event(request, require_live=require_live, require_plugin=require_plugin)
            if ret:
                return ret
            else:
                with scope(organizer=getattr(request, 'organizer', None)):
                    response = func(request=request, *args, **kwargs)
                    for receiver, r in process_response.send(request.event, request=request, response=response):
                        response = r

                    if isinstance(response, TemplateResponse):
                        response = response.render()

                    return response

        for attrname in dir(func):
            # Preserve flags like csrf_exempt
            if not attrname.startswith('__'):
                setattr(wrap, attrname, getattr(func, attrname))
        return wrap

    if function:
        return event_view_wrapper(function, require_live=require_live)
    return event_view_wrapper


def event_view(function=None, require_live=True):
    warnings.warn(
        'The event_view decorator is deprecated since it will be automatically applied by the URL routing '
        'layer when you use event_urls.',
        DeprecationWarning,
    )

    def noop(fn):
        return fn

    return function or noop


def build_position_additional_fields(event, position):
    """
    Collect plugin question fields (and badge options display) for one position.

    Used by both organizer order detail and buyer cart/order views so badge
    options stay consistent without duplicating signal wiring.
    """
    additional_fields = []
    seen_field_keys = set()
    data = position.meta_info_data
    for _receiver, response in sorted(
        question_form_fields.send(sender=event, position=position),
        key=lambda item: str(item[0]),
    ):
        if not response:
            continue
        for key, value in response.items():
            answer = data.get('question_form_data', {}).get(key)
            if hasattr(value, 'get_display_value'):
                answer = value.get_display_value(answer)
            additional_fields.append(
                {
                    'answer': answer,
                    'question': value.label,
                }
            )
            seen_field_keys.add(key)

    try:
        from eventyay.plugins.badges.utils import append_badge_options_additional_field
    except ImportError:
        pass
    else:
        append_badge_options_additional_field(
            event, position, additional_fields, present_keys=seen_field_keys
        )
    return additional_fields
