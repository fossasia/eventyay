import asyncio
import ipaddress
import json
import secrets
import socket
import time
from copy import deepcopy
from datetime import timedelta
from urllib.parse import urljoin, urlparse

import asgiref.sync
import requests as http_requests
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.timezone import now
from django_scopes import scope
from requests import RequestException
from sentry_sdk import add_breadcrumb, set_extra

from eventyay.base.operational_logging import OUTCOME_FAILURE, OUTCOME_SUCCESS, log_event
from eventyay.base.models.chat import Channel
from eventyay.base.models.room import AnonymousInvite, RoomConfigSerializer
from eventyay.base.services.event import (
    create_room,
    get_room_config_for_user,
    get_rooms,
    is_chat_channel_room,
    notify_event_change,
)
from eventyay.base.services.poll import get_polls, get_voted_polls
from eventyay.base.services.reactions import store_reaction
from eventyay.base.services.room import (
    MODERATED_CALL_MODULE_PERMISSIONS,
    delete_room,
    end_view,
    get_viewers,
    normalize_after_priority_change,
    reorder_rooms,
    restrict_module_config_patch,
    save_room,
    start_view,
    strip_webhook_secrets,
    validate_room_config_patch,
)
from eventyay.base.services.room_creation_gate import (
    newly_added_provider_modules,
    newly_added_server_backed_room_modules,
    user_can_create_server_backed_room_during_development,
    user_has_all_server_backed_room_create_permissions,
)
from eventyay.base.settings import (
    get_provider_for_module_type,
    is_room_visible_for_attendee,
    is_video_provider_enabled_for_organizer,
)
from eventyay.base.services.user import account_profile_revision_for_video_user
from eventyay.base.services.video_entitlements import check_video_entitlements
from eventyay.base.public_profile import visible_display_name
from eventyay.core.permissions import Permission
from eventyay.core.utils.redis import aredis
from eventyay.features.live.channels import (
    GROUP_EVENT,
    GROUP_ROOM,
    GROUP_ROOM_POLL_ALL_RESULTS,
    GROUP_ROOM_POLL_MANAGE,
    GROUP_ROOM_POLL_READ,
    GROUP_ROOM_POLL_RESULTS,
    GROUP_ROOM_QUESTION_MODERATE,
    GROUP_ROOM_QUESTION_READ,
    GROUP_ROOM_VIEWERS,
)
from eventyay.features.live.decorators import (
    command,
    event,
    require_event_permission,
    room_action,
)
from eventyay.features.live.exceptions import ConsumerException
from eventyay.features.live.modules.base import BaseModule
from eventyay.features.live.tasks import (
    WEBHOOK_TIMEOUT,
    build_system_message,
    deliver_chat_webhook,
    sign_webhook_body,
)
from eventyay.storage.external import (
    normalize_url,
    read_limited,
    resolve_public_addresses,
    send_pinned,
)

INVALID_CHALLENGE_JSON = object()
MAX_CHALLENGE_RESPONSE_BYTES = 64 * 1024


def read_challenge_response(resp):
    if resp.status_code != 200:
        return resp.status_code, None
    try:
        if isinstance(resp, http_requests.Response):
            body = read_limited(resp, MAX_CHALLENGE_RESPONSE_BYTES)
            if body is None:
                return resp.status_code, INVALID_CHALLENGE_JSON
            return resp.status_code, json.loads(body)
        return resp.status_code, resp.json()
    except (ValueError, UnicodeDecodeError):
        return resp.status_code, INVALID_CHALLENGE_JSON


def send_challenge_request(url, challenge_token, signature, addresses):
    if settings.DEBUG:
        resp = http_requests.get(
            url,
            params={"challenge": challenge_token},
            headers={"X-Eventyay-Signature": signature},
            timeout=WEBHOOK_TIMEOUT,
            allow_redirects=False,
        )
        return read_challenge_response(resp)
    with http_requests.Session() as session:
        # Environment proxies would connect by hostname and bypass the pinned address.
        session.trust_env = False
        request = session.prepare_request(
            http_requests.Request(
                "GET",
                url,
                params={"challenge": challenge_token},
                headers={"X-Eventyay-Signature": signature},
            )
        )
        resp = send_pinned(session, request, addresses, WEBHOOK_TIMEOUT)
        try:
            return read_challenge_response(resp)
        finally:
            resp.close()

is_room_visible_for_attendee_async = asgiref.sync.sync_to_async(
    is_room_visible_for_attendee, thread_sensitive=True
)
is_video_provider_enabled_for_organizer_async = asgiref.sync.sync_to_async(
    is_video_provider_enabled_for_organizer, thread_sensitive=True
)


def serialize_room_config(room_or_rooms, many=False):
    data = RoomConfigSerializer(room_or_rooms, many=many).data
    _strip_jitsi_secrets(data, many=many)
    return data


def _strip_jitsi_secrets(data, many=False):
    rooms = data if many else [data]
    for room in rooms:
        for module in room.get("module_config") or []:
            if module.get("type") != "call.jitsi":
                continue
            config = module.get("config")
            if isinstance(config, dict):
                for key in ("domain", "jwt_enabled", "app_id", "key_id", "app_secret"):
                    config.pop(key, None)


class RoomModule(BaseModule):
    prefix = "room"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.current_views = {}

    def _room_from_viewer_event(self, body):
        room_id = str(body.get("_room"))
        for room in self.current_views:
            if str(room.pk) == room_id:
                return room
        return None

    @staticmethod
    def _is_private_url(url):
        """Check if a URL points to a private/localhost address (SSRF protection)."""
        parsed = urlparse(url)
        hostname = parsed.hostname
        if not hostname:
            return True
        if hostname in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
            return True
        try:
            for info in socket.getaddrinfo(hostname, None):
                addr = info[4][0]
                if not ipaddress.ip_address(addr).is_global:
                    return True
        except (socket.gaierror, ValueError):
            return True
        return False

    async def _verify_webhook_challenges(self, old_module_config, new_module_config):
        """
        When module_config is updated, verify any new webhook URLs via
        challenge-response before allowing them to be saved.
        """
        old_webhooks = {}
        if isinstance(old_module_config, list):
            for module in old_module_config:
                if not isinstance(module, dict):
                    continue
                module_type = module.get("type")
                config = module.get("config")
                if isinstance(module_type, str) and isinstance(config, dict) and config.get("webhook_url"):
                    old_webhooks[module_type] = (config["webhook_url"], config.get("webhook_hmac_secret"))

        for module in new_module_config:
            if (
                not isinstance(module, dict)
                or not isinstance(module.get("type"), str)
                or not isinstance(module.get("config", {}), dict)
            ):
                raise ConsumerException("config.invalid", "Invalid room module configuration.")
            config = module.get("config", {})
            url = config.get("webhook_url")
            secret = config.get("webhook_hmac_secret")
            if not url:
                config.pop("webhook_hmac_secret", None)
                continue
            if secret is None or secret == "":
                raise ConsumerException(
                    "webhook.missing_secret",
                    "webhook_hmac_secret is required when webhook_url is set.",
                )
            if not isinstance(secret, str):
                raise ConsumerException("webhook.invalid_secret", "Webhook HMAC secret must be a string.")
            if not isinstance(url, str):
                raise ConsumerException("webhook.invalid_url", "Webhook URL must be a string.")
            try:
                parsed = urlparse(url)
            except ValueError:
                raise ConsumerException("webhook.invalid_url", "Invalid webhook URL.") from None
            scheme = (parsed.scheme or "").lower()
            if scheme not in ("https", "http"):
                raise ConsumerException(
                    "webhook.invalid_url",
                    "Webhook URL must use http or https.",
                )
            if scheme != "https" and not settings.DEBUG:
                raise ConsumerException(
                    "webhook.insecure_url",
                    "Webhook URL must use HTTPS in production.",
                )
            if parsed.fragment or parsed.username or parsed.password:
                raise ConsumerException(
                    "webhook.invalid_url",
                    "Webhook URL must not contain fragments or credentials.",
                )
            normalized_url = url
            addresses = ()
            # Block private/localhost targets (SSRF protection), skip in DEBUG
            if not settings.DEBUG:
                normalized_url = normalize_url(url)
                addresses = (
                    await asgiref.sync.sync_to_async(
                        resolve_public_addresses, thread_sensitive=False
                    )(normalized_url)
                    if normalized_url
                    else ()
                )
                if not addresses:
                    raise ConsumerException(
                        "webhook.invalid_url",
                        "Webhook URL must not point to a private network address.",
                    )
            # Only run challenge verification if the URL or the secret is new or changed
            if old_webhooks.get(module["type"]) == (url, secret):
                continue
            # Challenge verification. The token is signed with the secret, so a
            # receiver that checks the signature can reject a wrong secret now
            # instead of rejecting every chat message later.
            challenge_token = secrets.token_urlsafe(32)
            try:
                signature = sign_webhook_body(challenge_token, secret)
            except UnicodeEncodeError:
                raise ConsumerException("webhook.invalid_secret", "Invalid webhook HMAC secret.") from None
            try:
                status_code, data = await asgiref.sync.sync_to_async(
                    send_challenge_request, thread_sensitive=False
                )(normalized_url, challenge_token, signature, addresses)
            except RequestException:
                raise ConsumerException(
                    "webhook.verification_failed",
                    "Could not reach webhook URL for challenge verification.",
                )
            if status_code == 403:
                raise ConsumerException(
                    "webhook.verification_failed",
                    "The webhook receiver rejected the challenge signature (HTTP 403). Check the HMAC secret.",
                )
            if status_code == 404:
                raise ConsumerException(
                    "webhook.verification_failed",
                    "The webhook receiver returned HTTP 404. "
                    "Check the URL, or whether the receiver's channel is active.",
                )
            if status_code != 200:
                raise ConsumerException(
                    "webhook.verification_failed",
                    f"Webhook challenge returned HTTP {status_code}.",
                )
            if data is INVALID_CHALLENGE_JSON:
                raise ConsumerException(
                    "webhook.verification_failed",
                    "Webhook challenge response is not valid JSON.",
                )
            if not isinstance(data, dict) or data.get("challenge") != challenge_token:
                raise ConsumerException(
                    "webhook.verification_failed",
                    "Webhook challenge token mismatch.",
                )

    @command("enter")
    @room_action(permission_required=Permission.ROOM_VIEW)
    async def enter_room(self, body):
        is_orga = (
            await self.consumer.event.has_permission_async(
                user=self.consumer.user, room=self.room, permission=Permission.ROOM_UPDATE
            )
            or await self.consumer.event.has_permission_async(
                user=self.consumer.user, permission=Permission.EVENT_UPDATE
            )
        )
        if not is_orga:
            if not await is_room_visible_for_attendee_async(self.room):
                raise ConsumerException("room.disabled", "This room is currently not available.")

        await self.consumer.channel_layer.group_add(
            GROUP_ROOM.format(id=self.room.pk), self.consumer.channel_name
        )
        permissions = {
            Permission.ROOM_QUESTION_READ: GROUP_ROOM_QUESTION_READ,
            Permission.ROOM_QUESTION_MODERATE: GROUP_ROOM_QUESTION_MODERATE,
            Permission.ROOM_POLL_EARLY_RESULTS: GROUP_ROOM_POLL_ALL_RESULTS,
            Permission.ROOM_POLL_READ: GROUP_ROOM_POLL_READ,
            Permission.ROOM_POLL_MANAGE: GROUP_ROOM_POLL_MANAGE,
        }
        for permission, group_name in permissions.items():
            if await self.consumer.event.has_permission_async(
                user=self.consumer.user,
                room=self.room,
                permission=permission,
            ):
                await self.consumer.channel_layer.group_add(
                    group_name.format(id=self.room.pk),
                    self.consumer.channel_name,
                )

        if await self.consumer.event.has_permission_async(
            user=self.consumer.user,
            room=self.room,
            permission=Permission.ROOM_POLL_VOTE,
        ):
            # For polls, we have to add users to all groups they have already voted for
            voted_polls = await get_voted_polls(self.room, self.consumer.user)
            for poll in voted_polls:
                await self.consumer.channel_layer.group_add(
                    GROUP_ROOM_POLL_RESULTS.format(id=self.room.pk, poll=poll),
                    self.consumer.channel_name,
                )

        event_config = self.consumer.event.config or {}
        self.current_views[self.room], actual_view_count = await start_view(
            self.room,
            self.consumer.user,
            delete=not event_config.get("track_room_views", True),
        )
        await self._update_view_count(self.room, actual_view_count)

        await self.consumer.user.refresh_from_db_if_outdated(allowed_age=0)
        self.consumer.user._account_profile_revision = None
        viewer_revision = await database_sync_to_async(account_profile_revision_for_video_user)(
            self.consumer.user
        )
        viewer_event = {
            "type": "room.viewer.added",
            "user": self.consumer.user.serialize_public(
                trait_badges_map=event_config.get(
                    "trait_badges_map"
                )
            ),
            "_show_publicly": bool(self.consumer.user.show_publicly),
            "_room": str(self.room.pk),
        }
        if viewer_revision is not None:
            viewer_event["profile_revision"] = viewer_revision
        await get_channel_layer().group_send(
            GROUP_ROOM_VIEWERS.format(id=self.room.pk),
            viewer_event,
        )

        data = {}

        if await self.consumer.event.has_permission_async(
            user=self.consumer.user,
            room=self.room,
            permission=Permission.ROOM_VIEWERS,
        ):
            await self.consumer.channel_layer.group_add(
                GROUP_ROOM_VIEWERS.format(id=self.room.pk),
                self.consumer.channel_name,
            )
            data["viewers"] = await get_viewers(
                self.consumer.event,
                self.room,
                # Anyone allowed to see the viewer list (incl. kiosk displays)
                # should see all people currently in the room.
                include_private=True,
            )

        await self.consumer.send_success(data)

        if settings.SENTRY_DSN:
            add_breadcrumb(
                category="room",
                message=f"Entered room {self.room.pk} ({self.room.name})",
                level="info",
            )
            set_extra("last_room", str(self.room.pk))

    async def _leave_room(self, room):
        januscall = self.consumer.components.get("januscall")
        if januscall and hasattr(januscall, "cleanup_media_state_for_room"):
            await januscall.cleanup_media_state_for_room(room)
        if januscall and hasattr(januscall, "cleanup_raise_hand_for_room"):
            await januscall.cleanup_raise_hand_for_room(room)

        group_names = [
            GROUP_ROOM,
            GROUP_ROOM_QUESTION_MODERATE,
            GROUP_ROOM_QUESTION_READ,
            GROUP_ROOM_POLL_MANAGE,
            GROUP_ROOM_POLL_READ,
            GROUP_ROOM_VIEWERS,
        ]
        for group_name in group_names:
            await self.consumer.channel_layer.group_discard(
                group_name.format(id=room.pk), self.consumer.channel_name
            )
        for poll in await get_polls(room):
            await self.consumer.channel_layer.group_discard(
                GROUP_ROOM_POLL_RESULTS.format(id=room.pk, poll=poll["id"]),
                self.consumer.channel_name,
            )
        if room in self.current_views:
            actual_view_count, is_last = await end_view(
                self.current_views[room],
                delete=not (self.consumer.event.config or {}).get("track_room_views", True),
            )
            del self.current_views[room]
            await self._update_view_count(room, actual_view_count)
            if is_last:
                await get_channel_layer().group_send(
                    GROUP_ROOM_VIEWERS.format(id=room.pk),
                    {
                        "type": "room.viewer.removed",
                        "user_id": str(self.consumer.user.id),
                        "_show_publicly": bool(self.consumer.user.show_publicly),
                        "_room": str(room.pk),
                    },
                )

    async def _update_view_count(self, room, actual_view_count):
        if is_chat_channel_room(room):
            return
        async with aredis(f"room:approxcount:known:{room.pk}") as redis:
            prev_value = await redis.getset(
                f"room:approxcount:known:{room.pk}", actual_view_count
            )
            is_changed = True
            if prev_value is not None:
                try:
                    is_changed = int(prev_value) != actual_view_count
                except (ValueError, TypeError):
                    is_changed = True
            if is_changed:
                await redis.expire(f"room:approxcount:known:{room.pk}", 900)
                log_event(
                    'video',
                    'room.occupancy',
                    OUTCOME_SUCCESS,
                    event_id=getattr(self.consumer.event, 'pk', None),
                    object_id=room.pk,
                    occupancy=actual_view_count,
                )
                await self.consumer.channel_layer.group_send(
                    GROUP_EVENT.format(id=self.consumer.event.pk),
                    {
                        "type": "event.user_count_change",
                        "room": str(room.pk),
                        "users": actual_view_count,
                    },
                )

    @command("leave")
    @room_action()
    async def leave_room(self, body):
        await self._leave_room(self.room)
        await self.consumer.send_success({})

    async def dispatch_disconnect(self, close_code):
        for room in list(self.current_views.keys()):
            await self._leave_room(room)

    @command("react")
    @room_action(permission_required=Permission.ROOM_VIEW)
    async def send_reaction(self, body):
        reaction = body.get("reaction")
        if reaction not in (
            "👏",
            "❤️",
            "🎉",
            "👍",
            "🔥",
            "😂",
            "🤣",
            "😮",
            "😢",
            "🙌",
            "💯",
            "🤔",
            "👎",
        ):
            raise ConsumerException(
                code="room.unknown_reaction", message="Unknown reaction"
            )

        if body.get("context") == "januscall":
            redis_debounce_key = f"reactions:{self.consumer.event.id}:{body['room']}:{reaction}:{self.consumer.user.id}:januscall"
            async with aredis(redis_debounce_key) as redis:
                debounce = await redis.set(
                    redis_debounce_key,
                    "1",
                    ex=2,
                    nx=True,
                )
                if not debounce:
                    await self.consumer.send_success({})
                    return

            await self.consumer.send_success({})
            await self.consumer.channel_layer.group_send(
                GROUP_ROOM.format(id=self.room.pk),
                {
                    "type": "room.reaction",
                    "reaction": reaction,
                    "room": str(body["room"]),
                    "context": "januscall",
                    "user": str(self.consumer.user.id),
                    "display_name": visible_display_name(
                        self.consumer.user.profile, self.consumer.user.id
                    ),
                },
            )
            return

        redis_key = f"reactions:{self.consumer.event.id}:{body['room']}"
        redis_debounce_key = f"reactions:{self.consumer.event.id}:{body['room']}:{reaction}:{self.consumer.user.id}"

        # We want to send reactions out to anyone, but we want to aggregate them over short time frames ("ticks") to
        # make sure we do not send 500 messages if 500 people react in the same second, but just one.
        async with aredis(redis_debounce_key) as redis:
            debounce = await redis.set(
                redis_debounce_key,
                "1",
                ex=2,
                nx=True,
            )
            if not debounce:
                # User reacted in the 2 seconds, let's ignore this.
                await self.consumer.send_success({})
                return

        async with aredis(redis_key) as redis:
            # First, increase the number of reactions
            tr = redis.pipeline(transaction=True)
            tr.hsetnx(redis_key, "tick", int(time.time()))
            tr.hget(redis_key, "tick")
            tr.hincrby(redis_key, reaction, 1)
            tick_new, tick_start, _ = await tr.execute()

            await self.consumer.send_success({})

            if tick_new or time.time() - int(tick_start.decode()) > 3:
                # We're the first one to react since the last tick! It's our job to wait for the length of a tick, then
                # distribute the value to everyone.
                await asyncio.sleep(1)

                tr = redis.pipeline(transaction=True)
                tr.hgetall(redis_key)
                tr.delete(redis_key)
                val, _ = await tr.execute()
                if not val:
                    return
                await self.consumer.channel_layer.group_send(
                    GROUP_ROOM.format(id=self.room.pk),
                    {
                        "type": "room.reaction",
                        "reactions": {
                            k.decode(): int(v.decode())
                            for k, v in val.items()
                            if k.decode() != "tick"
                        },
                        "room": str(body["room"]),
                    },
                )
                for k, v in val.items():
                    if k.decode() != "tick":
                        await store_reaction(body["room"], k.decode(), int(v.decode()))
            # else: We're just contributing to the reaction counter that someone else started.

    @command("create")
    @require_event_permission(
        [
            Permission.EVENT_ROOMS_CREATE_STAGE,
            Permission.EVENT_ROOMS_CREATE_BBB,
            Permission.EVENT_ROOMS_CREATE_JITSI,
            Permission.EVENT_ROOMS_CREATE_CHAT,
            Permission.ROOM_UPDATE,
        ]
    )
    async def create_room(self, body):
        try:
            room = await create_room(self.consumer.event, body, self.consumer.user)
        except ValidationError as e:
            log_event('video', 'room.create', OUTCOME_FAILURE, error_code=getattr(e, 'code', None) or 'invalid', event_id=getattr(self.consumer.event, 'pk', None))
            await self.consumer.send_error(
                code=f"room.invalid.{e.code}", message=str(e)
            )
        else:
            await self.consumer.send_success(room)

    @event("reaction")
    async def push_reaction(self, body):
        await self.consumer.send_json(
            [
                body["type"],
                {k: v for k, v in body.items() if k != "type"},
            ]
        )

    @event("viewer.added")
    async def push_viewer_added(self, body):
        room = self._room_from_viewer_event(body)
        if not body.get("_show_publicly", True):
            can_view_private = await self.consumer.event.has_permission_async(
                user=self.consumer.user,
                room=room,
                permission=Permission.ROOM_VIEWERS,
            ) or await self.consumer.event.has_organizer_role_async(
                user=self.consumer.user,
                room=room,
            )
            if not can_view_private:
                return
        await self.consumer.send_json(
            [
                body["type"],
                {
                    k: v
                    for k, v in body.items()
                    if k != "type" and not k.startswith("_")
                },
            ]
        )

    @event("viewer.removed")
    async def push_viewer_removed(self, body):
        room = self._room_from_viewer_event(body)
        can_view_private = await self.consumer.event.has_permission_async(
            user=self.consumer.user,
            room=room,
            permission=Permission.ROOM_VIEWERS,
        ) or await self.consumer.event.has_organizer_role_async(
            user=self.consumer.user,
            room=room,
        )
        if body.get("_visibility_changed") and can_view_private:
            return
        if not body.get("_show_publicly", True) and not can_view_private:
            return
        await self.consumer.send_json(
            [
                body["type"],
                {
                    k: v
                    for k, v in body.items()
                    if k != "type" and not k.startswith("_")
                },
            ]
        )

    @event("stream.change")
    async def push_stream_change(self, body):
        await self.consumer.send_json(
            [
                'room.stream.change',
                {
                    'stream': body.get('stream'),
                    'reload': body.get('reload', False)
                }
            ]
        )

    @event("stream.will_change")
    async def push_stream_will_change(self, body):
        await self.consumer.send_json(
            [
                'room.stream.will_change',
                {
                    'stream': body.get('stream'),
                    'starts_at': body.get('starts_at')
                }
            ]
        )

    @event("create", refresh_user=True)
    async def push_room_info(self, body):
        # Refresh event data from database to ensure we have the latest configuration
        await database_sync_to_async(self.consumer.event.refresh_from_db)()
        conf = await get_room_config_for_user(
            body["room"], self.consumer.event.id, self.consumer.user
        )
        if conf is None or "room:view" not in conf["permissions"]:
            return
        await self.consumer.send_json(
            [
                body["type"],
                conf,
            ]
        )

    @command("config.list")
    @require_event_permission(Permission.ROOM_UPDATE)
    async def rooms_list(self, body):
        rooms = await database_sync_to_async(get_rooms)(self.consumer.event, user=self.consumer.user)
        await self.consumer.send_success(await database_sync_to_async(serialize_room_config)(rooms, many=True))

    @command("config.get")
    @room_action(
        permission_required=[
            Permission.ROOM_UPDATE,
            Permission.EVENT_UPDATE,
            Permission.ROOM_JITSI_MODERATE,
            Permission.ROOM_JANUSCALL_MODERATE,
            Permission.ROOM_BBB_MODERATE,
        ]
    )
    async def config_get(self, body):
        config = await database_sync_to_async(serialize_room_config)(self.room)
        if not await self._can_edit_full_room_config():
            config = strip_webhook_secrets(config)
        await self.consumer.send_success(config)

    async def _can_edit_full_room_config(self):
        """Whether the user may change any room setting, not just their call module's."""
        for permission in (Permission.ROOM_UPDATE, Permission.EVENT_UPDATE):
            if await self.consumer.event.has_permission_async(
                user=self.consumer.user, permission=permission, room=self.room
            ):
                return True
        return False

    async def _moderated_module_types(self):
        """Call module types in this room whose settings the user may moderate."""
        types = set()
        for module_type, permission in MODERATED_CALL_MODULE_PERMISSIONS.items():
            if await self.consumer.event.has_permission_async(
                user=self.consumer.user, permission=permission, room=self.room
            ):
                types.add(module_type)
        return types

    @command("config.patch")
    @room_action(
        permission_required=[
            Permission.ROOM_UPDATE,
            Permission.EVENT_UPDATE,
            Permission.ROOM_JITSI_MODERATE,
            Permission.ROOM_JANUSCALL_MODERATE,
            Permission.ROOM_BBB_MODERATE,
        ]
    )
    async def config_patch(self, body):
        """Handle live room configuration patch after validating module entitlements."""
        full_edit = await self._can_edit_full_room_config()
        if not full_edit:
            # The cached room may be up to 30s old; merge against the current stored config.
            await self.room.refresh_from_db_if_outdated()
            module_config = (
                restrict_module_config_patch(
                    self.room.module_config,
                    body.get("module_config"),
                    await self._moderated_module_types(),
                )
                if set(body) <= {"room", "channel", "module_config"}
                else None
            )
            if module_config is None:
                log_event('video', 'room.config', OUTCOME_FAILURE, error_code='denied', event_id=getattr(self.consumer.event, 'pk', None))
                await self.consumer.send_error(code="protocol.denied")
                return
            body = {"module_config": module_config}
        if 'module_config' in body:
            module_config = body['module_config']
            if not isinstance(module_config, list) or not all(
                isinstance(module, dict)
                and isinstance(module.get('type'), str)
                and isinstance(module.get('config', {}), dict)
                for module in module_config
            ):
                log_event('video', 'room.config', OUTCOME_FAILURE, error_code='invalid', event_id=getattr(self.consumer.event, 'pk', None))
                await self.consumer.send_error(code='config.invalid')
                return
            decision = await database_sync_to_async(check_video_entitlements)(
                self.consumer.event, body['module_config']
            )
            if not decision.allowed:
                await self.consumer.send_error(
                    code='config.entitlement_denied',
                    message=decision.message or 'Your plan does not include this video feature.',
                )
                return
            if full_edit:
                # Compare submitted webhook credentials against the latest saved config.
                await self.room.refresh_from_db_if_outdated()
        newly_added_server_modules = newly_added_server_backed_room_modules(
            self.room.module_config,
            body.get("module_config"),
        )
        if "module_config" in body and newly_added_server_modules:
            if not await user_can_create_server_backed_room_during_development(
                self.consumer.user
            ):
                await self.consumer.send_error(code="config.denied")
                log_event('video', 'room.config', OUTCOME_FAILURE, error_code='denied', event_id=getattr(self.consumer.event, 'pk', None))
                return
            if not await user_has_all_server_backed_room_create_permissions(
                self.consumer.event,
                self.consumer.user,
                newly_added_server_modules,
            ):
                await self.consumer.send_error(code="config.denied")
                log_event('video', 'room.config', OUTCOME_FAILURE, error_code='denied', event_id=getattr(self.consumer.event, 'pk', None))
                return

        if "module_config" in body:
            newly_added_providers = newly_added_provider_modules(
                self.room.module_config,
                body.get("module_config"),
            )
            for module in newly_added_providers:
                provider = get_provider_for_module_type(module.get("type"))
                if provider and not await is_video_provider_enabled_for_organizer_async(provider):
                    await self.consumer.send_error(
                        code="config.denied",
                        message=f"Video provider '{provider}' is disabled for room creation.",
                    )
                    log_event('video', 'room.config', OUTCOME_FAILURE, error_code='denied', event_id=getattr(self.consumer.event, 'pk', None))
                    return

        old = await database_sync_to_async(serialize_room_config)(self.room)
        validated_data, update_fields = await database_sync_to_async(
            validate_room_config_patch
        )(self.room, body, sanitize_interaction_modules=full_edit)
        if validated_data is not None:
            # Restricted patches restore every non-moderated module from the stored config.
            if full_edit and "module_config" in update_fields:
                # Keep the cached room intact until the candidate passes verification.
                module_config = deepcopy(validated_data["module_config"])
                await self._verify_webhook_challenges(old.get("module_config"), module_config)
                validated_data["module_config"] = module_config

            for field in update_fields:
                setattr(self.room, field, validated_data[field])

            # When module_config is updated, ensure open-viewer rooms have participant: [] so
            # implicit participant-role permissions (chat, questions, polls, BBB/join, etc.) work.
            # Only upgrade viewer: [] rooms missing participant; trait-restricted rooms unchanged.
            # Skip when the client sent trait_grants so explicit viewer-only configs stay put.
            if full_edit and "module_config" in update_fields and "trait_grants" not in body:
                trait_grants = dict(self.room.trait_grants or {})
                viewer_is_open = trait_grants.get("viewer") == []
                if viewer_is_open and "participant" not in trait_grants:
                    trait_grants["participant"] = []
                    self.room.trait_grants = trait_grants
                    update_fields.add("trait_grants")

            new = await save_room(
                self.consumer.event,
                self.room,
                list(update_fields),
                old_data=old,
                by_user=self.consumer.user,
            )
            if "sorting_priority" in update_fields:
                await database_sync_to_async(normalize_after_priority_change)(
                    self.consumer.event,
                    self.room.id,
                    self.room.sorting_priority,
                )
                await database_sync_to_async(self.room.refresh_from_db)(
                    fields=["sorting_priority"]
                )
                new = await database_sync_to_async(serialize_room_config)(self.room)
            if not full_edit:
                new = strip_webhook_secrets(new)
            if hasattr(self.consumer, "room_cache"):
                self.consumer.room_cache.pop(str(self.room.pk), None)
                self.consumer.room_cache.pop(self.room.pk, None)
            await self.consumer.send_success(new)
            await notify_event_change(self.consumer.event.id)
        else:
            log_event('video', 'room.config', OUTCOME_FAILURE, error_code='invalid', event_id=getattr(self.consumer.event, 'pk', None))
            await self.consumer.send_error(code="config.invalid")

    @command("webhook.test")
    @room_action(permission_required=[Permission.ROOM_UPDATE, Permission.EVENT_UPDATE])
    async def webhook_test(self, body):
        """Send a ``test`` system message to the room's saved chat webhook and report the HTTP status."""
        await self.room.refresh_from_db_if_outdated()
        modules = self.room.module_config
        if not isinstance(modules, list):
            modules = []
        chat_config = next(
            (
                m.get("config")
                for m in modules
                if isinstance(m, dict) and m.get("type") == "chat.native"
            ),
            None,
        )
        if not isinstance(chat_config, dict):
            chat_config = {}
        webhook_url = chat_config.get("webhook_url")
        hmac_secret = chat_config.get("webhook_hmac_secret")
        if not (
            isinstance(webhook_url, str)
            and webhook_url
            and isinstance(hmac_secret, str)
            and hmac_secret
        ):
            await self.consumer.send_error(
                code="webhook.not_configured",
                message="Save a webhook URL and HMAC secret for this room first.",
            )
            return
        if not settings.DEBUG and await asgiref.sync.sync_to_async(
            self._is_private_url, thread_sensitive=False
        )(webhook_url):
            await self.consumer.send_error(
                code="webhook.invalid_url",
                message="Webhook URL must not point to a private network address.",
            )
            return
        channel_id = await database_sync_to_async(self._chat_channel_id)()
        payload = build_system_message(
            self.room,
            "test",
            f"Test event from Eventyay room {self.room.name}",
            channel_id=channel_id,
        )
        status = await asgiref.sync.sync_to_async(
            deliver_chat_webhook, thread_sensitive=False
        )(payload, webhook_url, hmac_secret)
        await self.consumer.send_success(
            {"status": status, "ok": status is not None and 200 <= status <= 299}
        )

    def _chat_channel_id(self):
        with scope(event=self.consumer.event):
            channel = Channel.objects.filter(event_id=self.room.event_id, room=self.room).only("id").first()
        return channel.id if channel else None

    @command("config.reorder")
    @require_event_permission(Permission.ROOM_UPDATE)
    async def config_reorder(self, body):
        await reorder_rooms(self.consumer.event, body, self.consumer.user)
        rooms = await database_sync_to_async(get_rooms)(self.consumer.event, user=None)
        await self.consumer.send_success(await database_sync_to_async(serialize_room_config)(rooms, many=True))
        await notify_event_change(self.consumer.event.id)

    @command("delete")
    @room_action(permission_required=Permission.ROOM_DELETE)
    async def delete(self, body):
        try:
            await delete_room(self.consumer.event, self.room, by_user=self.consumer.user)
        except ValidationError as e:
            log_event('video', 'room.delete', OUTCOME_FAILURE, error_code='linked_sessions', event_id=getattr(self.consumer.event, 'pk', None), object_id=getattr(self.room, 'pk', None))
            message = e.messages[0] if getattr(e, 'messages', None) else str(e)
            await self.consumer.send_error(code='room.delete.linked_sessions', message=message)
            return
        await self.consumer.send_success()
        await get_channel_layer().group_send(
            f"event.{self.consumer.event.id}",
            {"type": "room.delete", "room": str(self.room.id)},
        )
        await notify_event_change(self.consumer.event.id)

    @event("delete")
    async def push_room_delete(self, body):
        await self.consumer.send_json([body["type"], {"id": body["room"]}])

    @command("schedule")
    @room_action(permission_required=Permission.ROOM_ANNOUNCE)
    async def change_schedule_data(self, body):
        old = await database_sync_to_async(serialize_room_config)(self.room)
        data = body.get("schedule_data")
        if data and not all(
            key in ["title", "session", "computeSession"] for key in data.keys()
        ):
            raise ConsumerException(
                code="room.unknown_schedule_data",
                message="Unknown schedule data",
            )

        await self.consumer.send_success({})
        self.room.schedule_data = data
        await save_room(
            self.consumer.event,
            self.room,
            ["schedule_data"],
            by_user=self.consumer.user,
            old_data=old,
        )
        await self.consumer.channel_layer.group_send(
            GROUP_ROOM.format(id=self.room.pk),
            {
                "type": "room.schedule",
                "schedule_data": data,
                "room": str(self.room.pk),
            },
        )

    @event("schedule")
    async def push_schedule_data(self, body):
        # Refresh event data from database to ensure we have the latest configuration
        await database_sync_to_async(self.consumer.event.refresh_from_db)()
        config = await get_room_config_for_user(
            body["room"], self.consumer.event.id, self.consumer.user
        )
        if config is None or "room:view" not in config["permissions"]:
            return
        await self.consumer.send_json(
            [
                body["type"],
                {
                    "room": config["id"],
                    "schedule_data": config.get("schedule_data"),
                },
            ]
        )

    @command("invite.anonymous.link")
    @room_action(
        permission_required=[
            Permission.ROOM_UPDATE,
            Permission.ROOM_INVITE_ANONYMOUS,
        ]
    )
    async def invite_anonymous_link(self, body):
        invite, created = await database_sync_to_async(
            AnonymousInvite.objects.get_or_create
        )(
            event=self.consumer.event,
            room=self.room,
            expires__gte=now() + timedelta(days=10),
            defaults=dict(
                expires=now() + timedelta(days=90),
            ),
        )
        await self.consumer.send_success(
            {"url": urljoin(settings.SHORT_URL, "/" + invite.short_token)}
        )
