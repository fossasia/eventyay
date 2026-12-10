from channels.auth import AuthMiddlewareStack
from channels.security.websocket import AllowedHostsOriginValidator
from django.urls import path

from . import consumers
from .announcement_consumer import EventAnnouncementConsumer

websocket_urlpatterns = [
    # The announcement consumer checks the same-origin host and a signed subscription for custom domains.
    path("ws/announcements/", AuthMiddlewareStack(EventAnnouncementConsumer.as_asgi())),
    path(
        "ws/event/<str:event>/",
        AllowedHostsOriginValidator(AuthMiddlewareStack(consumers.MainConsumer.as_asgi())),
    ),
]
