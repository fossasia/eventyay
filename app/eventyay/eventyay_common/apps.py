from django.apps import AppConfig


class EventyayConfig(AppConfig):
    name = 'eventyay.eventyay_common'

    def ready(self):
        # The signal handler imports models, which Django loads after app configuration.
        from . import signals  # noqa: F401
