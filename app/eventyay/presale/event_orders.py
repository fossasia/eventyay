from allauth.account.models import EmailAddress
from django.db.models import QuerySet
from django.http import HttpRequest
from django_scopes import scope

from eventyay.base.models import Event, Order
from eventyay.multidomain.urlreverse import eventreverse


def verified_buyer_email(request: HttpRequest) -> str | None:
    user = request.user
    if user.is_authenticated and user.email and EmailAddress.objects.filter(
        user=user, email__iexact=user.email, verified=True,
    ).exists():
        return user.email
    return None


def buyer_orders(request: HttpRequest, event: Event) -> QuerySet[Order]:
    if not hasattr(request, 'event_hub_buyer_email'):
        request.event_hub_buyer_email = verified_buyer_email(request)
    with scope(event=event, organizer=event.organizer):
        if not request.event_hub_buyer_email:
            return Order.objects.none()
        return event.orders.filter(email__iexact=request.event_hub_buyer_email).order_by('-datetime', '-pk')


def buyer_order_preview(request: HttpRequest, event: Event) -> list[Order]:
    if not hasattr(request, 'event_hub_order_preview'):
        request.event_hub_order_preview = {}
    if event.pk not in request.event_hub_order_preview:
        request.event_hub_order_preview[event.pk] = list(buyer_orders(request, event).only('code', 'secret')[:2])
    return request.event_hub_order_preview[event.pk]


def allows_public_order_history(event: Event) -> bool:
    return event.is_public and not event.private_testmode_tickets_enabled and not event.testmode


def event_orders_url(event: Event, order: Order | None = None) -> str:
    if order is not None:
        return eventreverse(event, 'presale:event.order', kwargs={'order': order.code, 'secret': order.secret})
    return eventreverse(event, 'presale:event.order.list')
