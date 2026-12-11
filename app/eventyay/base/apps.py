import stripe
from django.apps import AppConfig


# The API version our Stripe code is written against. Newer versions move or remove
# fields (e.g. Invoice.payment_intent), so upgrading the SDK must not change it.
STRIPE_API_VERSION = '2024-11-20.acacia'


class EventyayBaseConfig(AppConfig):
    name = 'eventyay.base'
    label = 'base'

    def ready(self):
        stripe.api_version = STRIPE_API_VERSION

        from .operational_logging import OUTCOME_SUCCESS, connect_operational_signals, log_event

        connect_operational_signals()
        from . import exporter  # NOQA
        from . import payment  # NOQA
        from . import exporters  # NOQA
        from . import invoice  # NOQA
        from . import notifications  # NOQA
        from . import email  # NOQA
        from . import anonymizer  # NOQA

        try:
            from eventyay.celery_app import app as celery_app  # NOQA
        except ImportError:
            pass

        log_event('core', 'config.loaded', OUTCOME_SUCCESS)


default_app_config = 'eventyay.base.EventyayBaseConfig'
try:
    import eventyay.celery_app as celery  # NOQA
except ImportError:
    pass
