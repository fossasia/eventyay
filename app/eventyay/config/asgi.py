"""
ASGI config for Eventyay project.

This is the main ASGI application entry point. Daphne and other ASGI servers
should load this file (eventyay.config.asgi:application).

It exposes the ASGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/5.1/howto/deployment/asgi/
"""

import os
import sys

os.environ.setdefault('EVY_RUNNING_ENVIRONMENT', 'production')
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'eventyay.config.settings')

# Initialize Django ASGI application early to ensure apps are loaded
from django.core.asgi import get_asgi_application

django_asgi_app = get_asgi_application()

# TODO: We shouldn't need to push down these imports after get_asgi_application.

from channels.auth import AuthMiddlewareStack
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import AllowedHostsOriginValidator
from django.conf import settings
from sentry_sdk.integrations.asgi import SentryAsgiMiddleware

from eventyay.base.migration_wait import program_name, wait_for_migrations
from eventyay.features.live import routing as live

# Only the Daphne server process waits. Tests and tools also import this module.
if program_name(sys.argv[0]) == 'daphne':
    wait_for_migrations('daphne')

# Configure ASGI application with WebSocket and HTTP support
application = ProtocolTypeRouter(
    {
        'websocket': AllowedHostsOriginValidator(
            AuthMiddlewareStack(URLRouter(live.websocket_urlpatterns))
        ),
        'http': django_asgi_app,
    }
)


# TODO: The Sentry issue seems to be fixed already.
class PatchedSentryAsgiMiddleware(SentryAsgiMiddleware):
    """
    Workaround for https://github.com/getsentry/sentry-python/issues/700.
    """

    def event_processor(self, event, hint, asgi_scope):
        asgi_scope.setdefault('method', 'WEBSOCKET')
        return super().event_processor(event, hint, asgi_scope)


# Wrap with Sentry middleware if configured
if settings.SENTRY_DSN:
    application = PatchedSentryAsgiMiddleware(application)
