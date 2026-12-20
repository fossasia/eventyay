import json
import logging
import time
from collections import OrderedDict

import requests
from celery.exceptions import MaxRetriesExceededError
from django.db.models import Exists, OuterRef, Q
from django.conf import settings
from django.dispatch import receiver
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy
from django_scopes import scope, scopes_disabled
from requests import RequestException

from eventyay.api.models import WebHook, WebHookCall, WebHookEventListener
from eventyay.api.signals import register_webhook_events
from eventyay.base.entitlements import check_entitlement
from eventyay.base.models import LogEntry
from eventyay.base.operational_logging import OUTCOME_FAILURE, OUTCOME_SUCCESS, log_event
from eventyay.base.services.tasks import ProfiledTask, TransactionAwareTask
from eventyay.celery_app import app
from eventyay.consts import SizeKey
from eventyay.storage.external import normalize_url, resolve_public_addresses, send_pinned

logger = logging.getLogger(__name__)
_ALL_EVENTS = None
WEBHOOK_TIMEOUT = 15


def resolve_webhook_target(url: str) -> tuple[str | None, tuple[str, ...]]:
    """Normalize an http(s) webhook target URL and resolve its public IP addresses."""
    normalized_url = normalize_url(url)
    if not normalized_url:
        return None, ()
    return normalized_url, resolve_public_addresses(normalized_url)


def validate_webhook_target_url(url: str, validation_error: type[Exception]) -> str:
    """Reject non-public webhook target URLs when DEBUG is disabled."""
    if not settings.DEBUG:
        normalized_url, addresses = resolve_webhook_target(url)
        if not normalized_url or not addresses:
            raise validation_error(
                _('Webhook target URL must use http or https and resolve to a public address.')
            )
    return url


def read_response_text(response: requests.Response, limit: int) -> str:
    """Read and decode up to ``limit`` bytes from a streamed response."""
    if limit <= 0:
        return ''
    content = bytearray()
    for chunk in response.iter_content(chunk_size=64 * 1024):
        if not chunk:
            continue
        remaining = limit - len(content)
        content += chunk[:remaining]
        if len(content) >= limit:
            break
    encoding = response.encoding or 'utf-8'
    return bytes(content).decode(encoding, errors='replace')[:limit]


def post_pinned_webhook(
    url: str,
    payload: dict,
    addresses: tuple[str, ...],
    limit: int,
) -> tuple[int, str]:
    """POST ``payload`` to ``url`` using pre-validated IP addresses without proxy bypass."""
    with requests.Session() as session:
        # Environment proxies would connect by hostname and bypass the pinned address.
        session.trust_env = False
        request = session.prepare_request(requests.Request('POST', url, json=payload))
        resp = send_pinned(session, request, addresses, WEBHOOK_TIMEOUT)
        try:
            return resp.status_code, read_response_text(resp, limit)
        finally:
            resp.close()


class WebhookEvent:
    def __init__(self):
        pass

    def __repr__(self):
        return '<WebhookEvent: {}>'.format(self.action_type)

    @property
    def action_type(self) -> str:
        """
        The action_type string that this notification handles, for example
        ``"pretix.event.order.paid"``. Only one notification type should be registered
        per action type.
        """
        raise NotImplementedError()  # NOQA

    @property
    def verbose_name(self) -> str:
        """
        A human-readable name of this notification type.
        """
        raise NotImplementedError()  # NOQA

    def build_payload(self, logentry: LogEntry) -> dict:
        """
        This is the main function that you should override. It is supposed to turn a log entry
        object into a dictionary that can be used as the webhook payload.
        """
        raise NotImplementedError()  # NOQA


def get_all_webhook_events():
    global _ALL_EVENTS

    if _ALL_EVENTS:
        return _ALL_EVENTS

    types = OrderedDict()
    for recv, ret in register_webhook_events.send(None):
        if isinstance(ret, (list, tuple)):
            for r in ret:
                types[r.action_type] = r
        else:
            types[ret.action_type] = ret
    _ALL_EVENTS = types
    return types


class ParametrizedOrderWebhookEvent(WebhookEvent):
    def __init__(self, action_type, verbose_name):
        self._action_type = action_type
        self._verbose_name = verbose_name
        super().__init__()

    @property
    def action_type(self):
        return self._action_type

    @property
    def verbose_name(self):
        return self._verbose_name

    def build_payload(self, logentry: LogEntry):
        order = logentry.content_object
        if not order:
            return None

        return {
            'notification_id': logentry.pk,
            'organizer': order.event.organizer.slug,
            'event': order.event.slug,
            'code': order.code,
            'action': logentry.action_type,
        }


class ParametrizedEventWebhookEvent(WebhookEvent):
    def __init__(self, action_type, verbose_name):
        self._action_type = action_type
        self._verbose_name = verbose_name
        super().__init__()

    @property
    def action_type(self):
        return self._action_type

    @property
    def verbose_name(self):
        return self._verbose_name

    def build_payload(self, logentry: LogEntry):
        if logentry.action_type == 'pretix.event.deleted':
            organizer = logentry.content_object
            return {
                'notification_id': logentry.pk,
                'organizer': organizer.slug,
                'event': logentry.parsed_data.get('slug'),
                'action': logentry.action_type,
            }

        event = logentry.content_object
        if not event:
            return None

        return {
            'notification_id': logentry.pk,
            'organizer': event.organizer.slug,
            'event': event.slug,
            'action': logentry.action_type,
        }


class ParametrizedSubEventWebhookEvent(WebhookEvent):
    def __init__(self, action_type, verbose_name):
        self._action_type = action_type
        self._verbose_name = verbose_name
        super().__init__()

    @property
    def action_type(self):
        return self._action_type

    @property
    def verbose_name(self):
        return self._verbose_name

    def build_payload(self, logentry: LogEntry):
        # do not use content_object, this is also called in deletion
        return {
            'notification_id': logentry.pk,
            'organizer': logentry.event.organizer.slug,
            'event': logentry.event.slug,
            'subevent': logentry.object_id,
            'action': logentry.action_type,
        }


class ParametrizedOrderPositionWebhookEvent(ParametrizedOrderWebhookEvent):
    def build_payload(self, logentry: LogEntry):
        d = super().build_payload(logentry)
        if d is None:
            return None
        d['orderposition_id'] = logentry.parsed_data.get('position')
        d['orderposition_positionid'] = logentry.parsed_data.get('positionid')
        d['checkin_list'] = logentry.parsed_data.get('list')
        d['first_checkin'] = logentry.parsed_data.get('first_checkin')
        return d


@receiver(register_webhook_events, dispatch_uid='base_register_default_webhook_events')
def register_default_webhook_events(sender, **kwargs):
    return (
        ParametrizedOrderWebhookEvent(
            'eventyay.event.order.placed',
            _('New order placed'),
        ),
        ParametrizedOrderWebhookEvent(
            'eventyay.event.order.placed.require_approval',
            _('New order requires approval'),
        ),
        ParametrizedOrderWebhookEvent(
            'eventyay.event.order.paid',
            _('Order marked as paid'),
        ),
        ParametrizedOrderWebhookEvent(
            'eventyay.event.order.canceled',
            _('Order canceled'),
        ),
        ParametrizedOrderWebhookEvent(
            'eventyay.event.order.reactivated',
            _('Order reactivated'),
        ),
        ParametrizedOrderWebhookEvent(
            'eventyay.event.order.expired',
            _('Order expired'),
        ),
        ParametrizedOrderWebhookEvent(
            'eventyay.event.order.modified',
            _('Order information changed'),
        ),
        ParametrizedOrderWebhookEvent(
            'eventyay.event.order.contact.changed',
            _('Order contact address changed'),
        ),
        ParametrizedOrderWebhookEvent(
            'eventyay.event.order.changed.*',
            _('Order changed'),
        ),
        ParametrizedOrderWebhookEvent(
            'eventyay.event.order.refund.created.externally',
            _('External refund of payment'),
        ),
        ParametrizedOrderWebhookEvent(
            'eventyay.event.order.approved',
            _('Order approved'),
        ),
        ParametrizedOrderWebhookEvent(
            'eventyay.event.order.denied',
            _('Order denied'),
        ),
        ParametrizedOrderPositionWebhookEvent(
            'pretix.event.checkin',
            _('Ticket checked in'),
        ),
        ParametrizedOrderPositionWebhookEvent(
            'pretix.event.checkin.reverted',
            _('Ticket check-in reverted'),
        ),
        ParametrizedEventWebhookEvent(
            'pretix.event.added',
            _('Event created'),
        ),
        ParametrizedEventWebhookEvent(
            'pretix.event.changed',
            _('Event details changed'),
        ),
        ParametrizedEventWebhookEvent(
            'pretix.event.deleted',
            _('Event details changed'),
        ),
        ParametrizedSubEventWebhookEvent(
            'eventyay.subevent.added',
            pgettext_lazy('subevent', 'Event series date added'),
        ),
        ParametrizedSubEventWebhookEvent(
            'eventyay.subevent.changed',
            pgettext_lazy('subevent', 'Event series date changed'),
        ),
        ParametrizedSubEventWebhookEvent(
            'eventyay.subevent.deleted',
            pgettext_lazy('subevent', 'Event series date deleted'),
        ),
    )


@app.task(base=TransactionAwareTask, max_retries=9, default_retry_delay=900, acks_late=True)
def notify_webhooks(logentry_ids: list):
    """Queue webhook deliveries for eligible log entries subject to plan entitlements."""
    if not isinstance(logentry_ids, list):
        logentry_ids = [logentry_ids]
    qs = LogEntry.all.select_related('event', 'event__organizer').filter(id__in=logentry_ids)
    _org, _at, webhooks = None, None, None
    for logentry in qs:
        if not logentry.organizer:
            logger.debug('Skipping webhook notification for log entry %d: no organizer', logentry.id)
            continue  # We need to know the organizer, skip this entry

        notification_type = logentry.webhook_type

        if not notification_type:
            logger.debug('Skipping webhook notification for log entry %d: no matching webhook event type for %s', logentry.id, logentry.action_type)
            continue  # Ignore, no webhooks for this event type

        if not check_entitlement(logentry.organizer, 'api.webhooks', event=logentry.event).allowed:
            continue

        if _org != logentry.organizer or _at != logentry.action_type or webhooks is None:
            _org = logentry.organizer
            _at = logentry.action_type

            # All webhooks that registered for this notification
            event_listener = WebHookEventListener.objects.filter(
                webhook=OuterRef('pk'), action_type=notification_type.action_type
            )
            webhooks = WebHook.objects.annotate(has_el=Exists(event_listener)).filter(
                organizer=logentry.organizer, has_el=True, enabled=True
            )
            if logentry.event_id:
                webhooks = webhooks.filter(Q(all_events=True) | Q(limit_events__pk=logentry.event_id))

        for wh in webhooks:
            send_webhook.apply_async(args=(logentry.id, notification_type.action_type, wh.pk))


@app.task(base=ProfiledTask, bind=True, max_retries=9, acks_late=True)
def send_webhook(self, logentry_id: int, action_type: str, webhook_id: int):
    """Deliver or retry a webhook call after verifying current plan entitlements."""
    # 9 retries with 2**(2*x) timing is roughly 72 hours
    with scopes_disabled():
        webhook = WebHook.objects.get(id=webhook_id)
    with scope(organizer=webhook.organizer):
        logentry = LogEntry.all.select_related('event').get(id=logentry_id)
        # Recheck queued deliveries and retries after a plan change.
        if not check_entitlement(webhook.organizer, 'api.webhooks', event=logentry.event).allowed:
            return
        types = get_all_webhook_events()
        event_type = types.get(action_type)
        if not event_type or not webhook.enabled:
            return  # Ignore, e.g. plugin not installed

        payload = event_type.build_payload(logentry)
        if payload is None:
            # Content object deleted?
            return

        t = time.time()

        try:
            try:
                response_limit = settings.MAX_SIZE_CONFIG[SizeKey.RESPONSE_SIZE_WEBHOOK]
                if settings.DEBUG:
                    resp = requests.post(
                        webhook.target_url,
                        json=payload,
                        timeout=WEBHOOK_TIMEOUT,
                        allow_redirects=False,
                    )
                    status_code = resp.status_code
                    response_body = resp.text[:response_limit]
                else:
                    normalized_url, addresses = resolve_webhook_target(webhook.target_url)
                    if not normalized_url or not addresses:
                        WebHookCall.objects.create(
                            webhook=webhook,
                            action_type=logentry.action_type,
                            target_url=webhook.target_url,
                            is_retry=self.request.retries > 0,
                            execution_time=time.time() - t,
                            return_code=0,
                            payload=json.dumps(payload),
                            response_body='Target URL blocked: must resolve to a public address.',
                        )
                        log_event(
                            'plugins',
                            'webhook.outbound',
                            OUTCOME_FAILURE,
                            error_code='blocked_url',
                            webhook_id=webhook.pk,
                            duration_ms=int((time.time() - t) * 1000),
                            retry_count=self.request.retries,
                        )
                        logger.warning(
                            'Blocked outbound webhook %s: target URL does not resolve to a public address',
                            webhook.pk,
                        )
                        return
                    status_code, response_body = post_pinned_webhook(
                        normalized_url, payload, addresses, response_limit
                    )

                success = 200 <= status_code <= 299
                WebHookCall.objects.create(
                    webhook=webhook,
                    action_type=logentry.action_type,
                    target_url=webhook.target_url,
                    is_retry=self.request.retries > 0,
                    execution_time=time.time() - t,
                    return_code=status_code,
                    payload=json.dumps(payload),
                    response_body=response_body,
                    success=success,
                )
                log_event(
                    'plugins',
                    'webhook.outbound',
                    OUTCOME_SUCCESS if success else OUTCOME_FAILURE,
                    error_code=None if success else 'http_error',
                    webhook_id=webhook.pk,
                    status=status_code,
                    duration_ms=int((time.time() - t) * 1000),
                    retry_count=self.request.retries,
                )
                if status_code == 410:
                    webhook.enabled = False
                    webhook.save()
                elif status_code > 299:
                    logger.warning('Outbound webhook %s returned HTTP %s', webhook.pk, status_code)
                    raise self.retry(
                        countdown=2 ** (self.request.retries * 2)
                    )  # max is 2 ** (8*2) = 65536 seconds = ~18 hours
            except RequestException as e:
                WebHookCall.objects.create(
                    webhook=webhook,
                    action_type=logentry.action_type,
                    target_url=webhook.target_url,
                    is_retry=self.request.retries > 0,
                    execution_time=time.time() - t,
                    return_code=0,
                    payload=json.dumps(payload),
                    response_body=str(e)[: settings.MAX_SIZE_CONFIG[SizeKey.RESPONSE_SIZE_WEBHOOK]],
                )
                log_event('plugins', 'webhook.outbound', OUTCOME_FAILURE, error_code='request_error', webhook_id=webhook.pk, duration_ms=int((time.time() - t) * 1000), retry_count=self.request.retries)
                logger.exception('Outbound webhook %s request failed', webhook.pk)
                raise self.retry(
                    countdown=2 ** (self.request.retries * 2)
                )  # max is 2 ** (8*2) = 65536 seconds = ~18 hours
        except MaxRetriesExceededError:
            log_event('plugins', 'webhook.outbound', OUTCOME_FAILURE, error_code='retries_exhausted', webhook_id=webhook.pk, retry_count=self.request.retries)
            logger.error('Outbound webhook %s exhausted retries', webhook.pk)
