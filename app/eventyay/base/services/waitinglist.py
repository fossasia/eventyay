from datetime import timedelta

from django.db.models import Exists, OuterRef, Q
from django.dispatch import receiver
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Event, User, WaitingListEntry
from eventyay.base.models.waitinglist import (
    RETRY_DELAY,
    WaitingListBusy,
    WaitingListException,
    WaitingListUnavailable,
)
from eventyay.base.services.tasks import EventTask
from eventyay.base.signals import order_canceled, order_changed, periodic_task
from eventyay.celery_app import app


@app.task(base=EventTask, bind=True, max_retries=5)
def assign_automatically(self, event: Event, user_id: int = None, subevent_id: int = None, sent: int = 0):
    """Assign vouchers by priority, retrying temporary contention without losing the count."""
    user = User.objects.get(pk=user_id) if user_id else None
    with scope(event=event):
        subevent_id = event.subevents.get(pk=subevent_id).pk if subevent_id and event.has_subevents else None
        entries = WaitingListEntry.objects.filter(event=event, voucher__isnull=True).select_related(
            'event', 'product', 'variation', 'subevent'
        )
        if subevent_id is not None:
            entries = entries.filter(subevent_id=subevent_id)

        def eligible(entry):
            # The locked refresh can see a date change made after the initial query.
            return (
                (subevent_id is None or entry.subevent_id == subevent_id)
                and (entry.subevent or entry.event).presale_is_running
                and (entry.subevent is None or entry.subevent.active)
                and entry.product.is_available()
                and (entry.variation is None or entry.variation.is_available(subevent=entry.subevent))
            )

        def has_available_capacity(entry):
            if not eligible(entry):
                return False
            target = entry.variation or entry.product
            remaining = target.check_quotas(count_waitinglist=False, subevent=entry.subevent)[1]
            return remaining is None or remaining >= 1

        unavailable = set()
        for entry in entries:
            key = (entry.product_id, entry.variation_id, entry.subevent_id)
            if key in unavailable:
                if not has_available_capacity(entry):
                    continue
                unavailable.discard(key)
            try:
                entry.send_voucher(user=user, eligible=eligible)
            except WaitingListBusy as exc:
                raise self.retry(args=(event.pk, user_id, subevent_id, sent), kwargs={}, countdown=RETRY_DELAY, exc=exc)
            except WaitingListUnavailable:
                # The entry may have changed product, variation, or date during the refresh.
                unavailable.add((entry.product_id, entry.variation_id, entry.subevent_id))
                continue
            except WaitingListException:
                continue
            sent += 1

    return sent


@receiver(signal=periodic_task)
@scopes_disabled()
def process_waitinglist(sender, **kwargs):
    pending_entries = WaitingListEntry.objects.filter(event=OuterRef('pk'), voucher__isnull=True)
    qs = (
        Event.objects.filter(Exists(pending_entries), live=True)
        .exclude(
            Q(date_to__isnull=True) | Q(date_to__lt=now() - timedelta(days=14)),
            Q(presale_end__isnull=True) | Q(presale_end__lt=now() - timedelta(days=14)),
            has_subevents=False,
            date_from__lt=now() - timedelta(days=14),
        )
        .prefetch_related('_settings_objects', 'organizer___settings_objects')
        .select_related('organizer')
    )
    for e in qs:
        if e.settings.waiting_list_auto and (e.presale_is_running or e.has_subevents):
            assign_automatically.apply_async(args=(e.pk,))


@receiver(signal=order_canceled, dispatch_uid='waitinglist_order_canceled')
def on_order_canceled(sender, order, **kwargs):
    """
    When an order is canceled, immediately trigger waiting list assignment
    if automatic assignment is enabled for the event.
    """
    event = sender
    
    # Check if waiting list auto-assignment is enabled
    if not event.settings.get('waiting_list_enabled', as_type=bool):
        return
    
    if not event.settings.get('waiting_list_auto', as_type=bool):
        return
    
    # Check if event is still selling tickets
    if not (event.presale_is_running or event.has_subevents):
        return
    
    # Get unique subevents from canceled order positions
    subevents = set()
    for position in order.positions.all():
        if position.subevent:
            subevents.add(position.subevent.pk)
    
    # Trigger assignment for the main event
    if not subevents or not event.has_subevents:
        assign_automatically.apply_async(args=(event.pk,))
    else:
        # Trigger assignment for each affected subevent
        for subevent_id in subevents:
            assign_automatically.apply_async(args=(event.pk, None, subevent_id))


@receiver(signal=order_changed, dispatch_uid='waitinglist_order_changed')
def on_order_changed(sender, order, **kwargs):
    """
    When an order is modified (e.g., positions canceled), immediately trigger
    waiting list assignment if automatic assignment is enabled for the event.
    """
    event = sender
    
    # Check if waiting list auto-assignment is enabled
    if not event.settings.get('waiting_list_enabled', as_type=bool):
        return
    
    if not event.settings.get('waiting_list_auto', as_type=bool):
        return
    
    # Check if event is still selling tickets
    if not (event.presale_is_running or event.has_subevents):
        return
    
    # Get unique subevents from order positions
    subevents = set()
    for position in order.positions.all():
        if position.subevent:
            subevents.add(position.subevent.pk)
    
    # Trigger assignment for the main event
    if not subevents or not event.has_subevents:
        assign_automatically.apply_async(args=(event.pk,))
    else:
        # Trigger assignment for each affected subevent
        for subevent_id in subevents:
            assign_automatically.apply_async(args=(event.pk, None, subevent_id))
