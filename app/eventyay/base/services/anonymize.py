from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _
from django_scopes import scope

from eventyay.base.anonymizer import apply_ticketing_anonymizers
from eventyay.base.models import Order
from eventyay.helpers.anonymization import ANONYMIZED_EMAIL_DOMAIN, anonymized_email


ANONYMIZED_ORDER_EDIT_ERROR = _('Personal data cannot be edited on an anonymized order.')


def lock_order_for_identity_edit(order: Order) -> Order:
    with scope(organizer=order.event.organizer_id, event=order.event_id):
        return Order.objects.select_for_update().get(event_id=order.event_id, pk=order.pk)


def is_order_event_ended(order: Order, current_time=None) -> bool:
    """
    Returns True if the event (and any subevent associated with the order's positions)
    has ended as of current_time (default now()). Returns False if an end time cannot
    be resolved or is in the future.
    """
    if current_time is None:
        current_time = now()

    event = order.event
    if event.has_subevents:
        subevent_ids = [
            sid for sid in order.all_positions.values_list('subevent_id', flat=True).distinct()
            if sid is not None
        ]
        if subevent_ids:
            subevents = event.subevents.filter(id__in=subevent_ids)
            if not subevents.exists():
                return False
            for se in subevents:
                end_time = se.date_to or se.date_from
                if not end_time or current_time <= end_time:
                    return False
            return True

    end_time = event.date_to or event.date_from
    if not end_time or current_time <= end_time:
        return False
    return True


def anonymize_order_mail_recipients(order: Order) -> int:
    """
    Replace the addresses that mass emails to attendees were sent to for ``order``. One recipient row can
    cover several orders with the same address, so a row is changed only once all of its orders are
    anonymized. Event-wide anonymization replaces all remaining rows when it completes.
    """
    from eventyay.plugins.sendmail.models import ComposingFor, EmailQueueToUser

    count = 0
    recipients = EmailQueueToUser.objects.filter(
        mail__event_id=order.event_id,
        mail__composing_for=ComposingFor.ATTENDEES,
        team__isnull=True,
        orders__contains=[order.pk],
    ).exclude(email__endswith=f'@{ANONYMIZED_EMAIL_DOMAIN}')
    for recipient in recipients.select_for_update(of=('self',)):
        if Order.objects.filter(pk__in=recipient.orders, is_anonymized=False).exists():
            continue
        EmailQueueToUser.objects.filter(pk=recipient.pk).update(email=anonymized_email('recipient'), error=None)
        count += 1
    return count


@transaction.atomic
def anonymize_order(order: Order, user=None, auth=None) -> None:
    """
    Replaces the identity of the buyer and attendees of an order once its event has ended.

    Nothing is deleted: positions, payments, invoices and check-ins stay and remain linked to an anonymous
    buyer. Answers to questions stay only where their type cannot identify anyone. The user account that
    placed the order is not changed, but it no longer sees the order because accounts are linked to orders
    by email address only. Running this again on an anonymized order applies the current rules.
    """
    with scope(organizer=order.event.organizer, event=order.event):
        if not is_order_event_ended(order):
            raise ValidationError(_('Order ticketing data cannot be anonymized before the associated event has ended.'))

        order.refresh_from_db(from_queryset=Order.objects.select_for_update())
        apply_ticketing_anonymizers(order, order.event.get_ticketing_anonymizers())
        anonymize_order_mail_recipients(order)
        order.log_action('eventyay.event.order.anonymized', user=user, auth=auth)
