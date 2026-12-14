from django.apps import AppConfig


class BankTransferDataApp(AppConfig):
    """
    Bank transfer is no longer supported. The app stays installed only so that imported bank statements
    remain in the database, are deleted with their event and are still anonymized.
    """

    name = 'eventyay.plugins.banktransfer'

    def ready(self):
        from . import signals  # NOQA
