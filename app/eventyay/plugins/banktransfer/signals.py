from django.dispatch import receiver

from eventyay.base.signals import register_ticketing_anonymizers

from .anonymizer import BankTransactionAnonymizer


@receiver(register_ticketing_anonymizers, dispatch_uid='anonymizer_banktransfer')
def register_anonymizer(sender, **kwargs):
    return BankTransactionAnonymizer
