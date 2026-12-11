from allauth.account.models import EmailAddress
from allauth.account.signals import email_changed
from django.db import transaction
from django.dispatch import receiver
from django.utils.timezone import now
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Event, Order


@receiver(email_changed, sender=EmailAddress)
@transaction.atomic
def update_order_contact_emails(
    sender, from_email_address: EmailAddress | None, to_email_address: EmailAddress, **kwargs
) -> None:
    if (
        not from_email_address
        or not from_email_address.verified
        or not to_email_address.verified
        or from_email_address.email == to_email_address.email
    ):
        return

    order_filter = {'email__iexact': from_email_address.email, 'is_anonymized': False}
    # Account orders can span organizers, so discover the affected events across scopes.
    with scopes_disabled():
        event_ids = list(Order.objects.filter(**order_filter).order_by().values_list('event_id', flat=True).distinct())
    changed_at = now()
    for event in Event.objects.filter(pk__in=event_ids).select_related('organizer').order_by('pk').iterator():
        with scope(event=event, organizer=event.organizer):
            Order.objects.filter(event=event, **order_filter).update(
                email=to_email_address.email,
                last_modified=changed_at,
            )
