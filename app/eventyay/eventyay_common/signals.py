import json
import logging

from allauth.account.models import EmailAddress
from allauth.account.signals import email_changed
from django.db import transaction
from django.dispatch import receiver
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Event, Order, User


logger = logging.getLogger(__name__)


def update_order_contact_email(order: Order, new_email: str, user: User) -> None:
    old_email = order.email
    order.email = new_email
    fields = ['email']
    log_data = {'old_email': old_email, 'new_email': new_email}
    try:
        meta_info = order.meta_info_data
    except json.JSONDecodeError:
        logger.warning(
            'Could not parse meta_info JSON for order %s while syncing contact email',
            order.code,
        )
        log_data['meta_info_skipped'] = True
        meta_info = None
    if isinstance(meta_info, dict):
        contact = meta_info.get('contact_form_data')
        if isinstance(contact, dict) and 'email' in contact:
            contact['email'] = new_email
            order.meta_info = json.dumps(meta_info)
            fields.append('meta_info')
    order.save(update_fields=fields)
    order.log_action(
        'eventyay.event.order.contact.changed',
        data=log_data,
        user=user,
    )


@receiver(email_changed, sender=EmailAddress)
@transaction.atomic
def update_order_contact_emails(
    sender, user: User, from_email_address: EmailAddress | None, to_email_address: EmailAddress, **kwargs
) -> None:
    if (
        not from_email_address
        or not from_email_address.verified
        or not to_email_address.verified
        or from_email_address.email == to_email_address.email
    ):
        return

    if user and user.pk:
        User.objects.select_for_update().only('pk').filter(pk=user.pk).first()

    order_filter = {'email__iexact': from_email_address.email, 'is_anonymized': False}
    # Account orders can span organizers, so discover the affected events across scopes.
    with scopes_disabled():
        event_ids = list(Order.objects.filter(**order_filter).order_by().values_list('event_id', flat=True).distinct())
    for event in Event.objects.filter(pk__in=event_ids).select_related('organizer').order_by('pk').iterator():
        with scope(event=event, organizer=event.organizer):
            orders = Order.objects.select_for_update().filter(event=event, **order_filter).order_by('pk')
            for order in orders.iterator():
                order.event = event
                update_order_contact_email(order, to_email_address.email, user)
