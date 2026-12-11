from datetime import timedelta

from django.conf import settings
from django.core.management import call_command
from django.db import transaction
from django.dispatch import receiver
from django.utils.timezone import now
from django_scopes import scopes_disabled

from eventyay.base.models import CachedCombinedTicket, CachedTicket

from ..models import CachedFile, CartPosition, InvoiceAddress
from ..signals import periodic_task


@receiver(signal=periodic_task)
@scopes_disabled()
def clean_cart_positions(sender, **kwargs):
    for cp in CartPosition.objects.filter(expires__lt=now() - timedelta(days=14), addon_to__isnull=False):
        cp.delete()
    for cp in CartPosition.objects.filter(expires__lt=now() - timedelta(days=14), addon_to__isnull=True):
        cp.delete()
    for ia in InvoiceAddress.objects.filter(order__isnull=True, last_modified__lt=now() - timedelta(days=14)):
        ia.delete()


@receiver(signal=periodic_task)
@scopes_disabled()
def clean_cached_files(sender, **kwargs):
    expired = CachedFile.objects.filter(expires__lt=now())
    for file_id in expired.values_list('pk', flat=True).iterator():
        with transaction.atomic():
            cached_file = expired.select_for_update().filter(pk=file_id).first()
            if cached_file is not None:
                cached_file.delete()


@receiver(signal=periodic_task)
@scopes_disabled()
def clean_cached_tickets(sender, **kwargs):
    cutoff = now() - settings.CACHE_TICKETS_MAX_AGE
    for cf in CachedTicket.objects.filter(created__lte=cutoff):
        cf.delete()
    for cf in CachedCombinedTicket.objects.filter(created__lte=cutoff):
        cf.delete()
    for cf in CachedTicket.objects.filter(created__lte=now() - timedelta(minutes=30), file__isnull=True):
        cf.delete()
    for cf in CachedCombinedTicket.objects.filter(created__lte=now() - timedelta(minutes=30), file__isnull=True):
        cf.delete()


@receiver(signal=periodic_task)
@scopes_disabled()
def clearsessions(sender, **kwargs):
    call_command('clearsessions')
