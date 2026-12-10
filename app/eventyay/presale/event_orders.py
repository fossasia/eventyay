from django.db.models import QuerySet
from django.http import HttpRequest
from django_scopes import scope

from eventyay.base.models import Event, Order
from eventyay.multidomain.urlreverse import eventreverse


def buyer_orders(request: HttpRequest, event: Event) -> QuerySet[Order]:
    with scope(event=event, organizer=event.organizer):
        if not request.user.is_authenticated or not request.user.email:
            return Order.objects.none()
        return event.orders.filter(email__iexact=request.user.email).order_by('-datetime', '-pk')


def buyer_order_preview(request: HttpRequest, event: Event) -> list[Order]:
    if not hasattr(request, 'event_hub_order_preview'):
        request.event_hub_order_preview = {}
    if event.pk not in request.event_hub_order_preview:
        request.event_hub_order_preview[event.pk] = list(buyer_orders(request, event).only('code', 'secret')[:2])
    return request.event_hub_order_preview[event.pk]


def event_orders_url(event: Event, order: Order | None = None) -> str:
    if order is not None:
        return eventreverse(event, 'presale:event.order', kwargs={'order': order.code, 'secret': order.secret})
    return eventreverse(event, 'presale:event.order.list')
