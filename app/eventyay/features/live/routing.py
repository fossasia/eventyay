from channels.auth import AuthMiddlewareStack
from channels.security.websocket import AllowedHostsOriginValidator
from django.urls import path

from . import consumers
from .announcement_consumer import EventAnnouncementConsumer

video_socket = AuthMiddlewareStack(consumers.MainConsumer.as_asgi())


async def video_application(scope, receive, send):
    await AllowedHostsOriginValidator(video_socket)(scope, receive, send)


websocket_urlpatterns = [
    # The announcement consumer checks the same-origin host and a signed subscription for custom domains.
    path("ws/announcements/", AuthMiddlewareStack(EventAnnouncementConsumer.as_asgi())),
    path("ws/event/<str:event>/", video_application),
]
