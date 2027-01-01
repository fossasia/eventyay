import datetime
import logging
import time
import uuid
from collections.abc import Iterable, Mapping
from typing import TypedDict
from urllib.parse import urljoin

import jwt
from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async
from channels.exceptions import ChannelFull
from django.conf import settings
from django.core.signing import dumps
from django.db import DatabaseError
from django.urls import reverse
from redis.exceptions import RedisError
from sentry_sdk import set_user

from eventyay.base.models import User
from eventyay.base.models.auth import ShortToken
from eventyay.base.public_profile import (
    VISIBILITY_VALUES,
    profile_for_public_display,
    resolve_visibility,
    show_publicly_for_visibility,
)
from eventyay.base.settings import GlobalSettingsObject
from eventyay.core.permissions import Permission
from eventyay.base.services.announcement import get_announcements
from eventyay.base.services.chat import ChatService
from eventyay.base.services.connections import (
    get_user_connection_count,
    register_user_connection,
    unregister_user_connection,
)
from eventyay.base.services.user import (
    AuthError,
    block_user,
    delete_user,
    end_view,
    get_blocked_users,
    get_public_user,
    get_public_users,
    get_user_by_id,
    list_users,
    list_users_table,
    login,
    publish_video_visibility,
    set_user_banned,
    set_user_free,
    set_user_silenced,
    unblock_user,
    update_user,
    user_broadcast,
    video_broadcast_payload,
    video_visibility_room_messages,
)
from eventyay.core.utils.redis import aredis
from eventyay.core.utils.statsd import statsd
from eventyay.features.importers.tasks import conftool_update_schedule
from eventyay.features.live.channels import GROUP_USER, GROUP_EVENT
from eventyay.features.live.decorators import command, event, require_event_permission
from eventyay.features.live.modules.base import BaseModule
from eventyay.base.operational_logging import OUTCOME_FAILURE, log_event

logger = logging.getLogger(__name__)


class KioskJwtConfig(TypedDict, total=False):
    secret: str
    audience: str
    issuer: str


class KioskLoginPayload(TypedDict, total=False):
    uid: str
    traits: list[str]


def kiosk_jwt_config(event) -> KioskJwtConfig | None:
    jwt_secrets = (event.config or {}).get("JWT_secrets") or []
    if not jwt_secrets:
        return None
    return jwt_secrets[0]


def decode_kiosk_login_payload(
    long_token: str, jwt_config: Mapping[str, str]
) -> KioskLoginPayload | None:
    try:
        payload = jwt.decode(
            long_token,
            jwt_config.get("secret", ""),
            algorithms=["HS256"],
            audience=jwt_config.get("audience", ""),
            issuer=jwt_config.get("issuer", ""),
        )
    except jwt.InvalidTokenError:
        return None
    if payload.get("traits") != ["-kiosk"]:
        return None
    return payload


def existing_kiosk_short_tokens(
    event, token_ids: Iterable[str | None], jwt_config: Mapping[str, str]
) -> dict[str, str]:
    """Return unexpired launch tokens for the given kiosk ids."""
    wanted = {token_id for token_id in token_ids if token_id}
    found: dict[str, str] = {}
    if not wanted:
        return found
    now = datetime.datetime.now(datetime.timezone.utc)
    rows = (
        ShortToken.objects.filter(
            event=event,
            expires__gt=now,
            kiosk_token_id__in=wanted,
        )
        .only("short_token", "long_token", "kiosk_token_id")
        .order_by("id")
    )
    for row in rows:
        token_id = row.kiosk_token_id
        if not token_id or token_id in found:
            continue
        payload = decode_kiosk_login_payload(row.long_token, jwt_config)
        if payload and payload.get("uid") == token_id:
            found[token_id] = row.short_token
    return found


def create_kiosk_login_token(
    event, token_id: str, jwt_config: Mapping[str, str]
) -> str:
    iat = datetime.datetime.now(datetime.timezone.utc)
    exp = iat + datetime.timedelta(days=365)
    payload = {
        "iss": jwt_config.get("issuer", ""),
        "aud": jwt_config.get("audience", ""),
        "exp": exp,
        "iat": iat,
        "uid": token_id,
        "traits": ["-kiosk"],
    }
    token = jwt.encode(payload, jwt_config.get("secret", ""), algorithm="HS256")
    short_token = ShortToken(
        event=event,
        long_token=token,
        expires=exp,
        kiosk_token_id=token_id,
    )
    short_token.save()
    return short_token.short_token


def issue_kiosk_login_token(event, token_id):
    """Return a kiosk login token, reusing an unexpired one when it exists."""
    jwt_config = kiosk_jwt_config(event)
    if not jwt_config or not token_id:
        return None
    existing = existing_kiosk_short_tokens(event, [token_id], jwt_config)
    if token_id in existing:
        return existing[token_id]
    return create_kiosk_login_token(event, token_id, jwt_config)


def attach_kiosk_launch_tokens(event, users):
    jwt_config = kiosk_jwt_config(event)
    if not jwt_config:
        for user in users:
            user["token"] = None
        return users
    existing = existing_kiosk_short_tokens(
        event,
        [user.get("token_id") for user in users],
        jwt_config,
    )
    for user in users:
        token_id = user.get("token_id")
        if not token_id:
            user["token"] = None
            continue
        if token_id not in existing:
            existing[token_id] = create_kiosk_login_token(event, token_id, jwt_config)
        user["token"] = existing[token_id]
    return users

DROP_EXCESS_CHANNELS_LUA = """
local total_channels = redis.call("LLEN", KEYS[1])
local connection_limit = tonumber(ARGV[1])
if total_channels <= connection_limit then
    return {}
end
local num_to_drop = total_channels - connection_limit
local channels_to_drop = redis.call("LRANGE", KEYS[1], 0, num_to_drop - 1)
redis.call("LTRIM", KEYS[1], num_to_drop, -1)
return channels_to_drop
"""


def announcements_enabled(event_config):
    # login() already resolved the event setting in its sync context, so no extra DB read here.
    live_features = (event_config or {}).get("world", {}).get("live_features", {})
    return bool(live_features.get("announcements"))


class AuthModule(BaseModule):
    prefix = "user"

    def __init__(self, consumer):
        super().__init__(consumer)
        self._current_view = None

    def _event_config(self):
        """Return event config dict (never None)."""
        return (getattr(self.consumer.event, "config", None) or {}) if self.consumer.event else {}

    async def _include_admin_user_info(self):
        """Admin user list/detail fields match EVENT_USERS_LIST UI, not only manage."""
        return await self.consumer.event.has_permission_async(
            user=self.consumer.user,
            permission=Permission.EVENT_USERS_LIST,
        )

    async def login(self, body):
        kwargs = {
            "event": self.consumer.event,
        }
        body = body or {}
        query_string = self.consumer.scope.get("query_string", b"").decode()
        # Only true organizer area connections can ever request organizer mode
        is_organizer_requested = bool(
            body.get("is_organizer")
            and "organizer=1" in query_string
        )

        if "token" not in body or not body.get("token"):
            session_user = self.consumer.scope.get("user")
            session = self.consumer.scope.get("session")
            session_key = getattr(session, "session_key", None)
            is_authorized_session_user = False
            if session_user and getattr(session_user, "is_authenticated", False):
                from eventyay.eventyay_common.video.traits_sync import is_platform_event_admin
                is_admin = await database_sync_to_async(is_platform_event_admin)(
                    session_user,
                    session_key=session_key,
                    require_session_key=True,
                )
                has_perm = await database_sync_to_async(
                    lambda: session_user.has_event_permission(
                        self.consumer.event.organizer, self.consumer.event
                    ) or session_user.has_organizer_permission(
                        self.consumer.event.organizer
                    )
                )()
                is_authorized_session_user = bool(is_admin or has_perm)

            if is_authorized_session_user and is_organizer_requested:
                kwargs["platform_user"] = session_user
                kwargs["session_key"] = session_key
                kwargs["is_organizer"] = True
            elif session_user and getattr(session_user, "is_authenticated", False):
                kwargs["platform_user"] = session_user
                kwargs["session_key"] = session_key
                kwargs["is_organizer"] = False
            else:
                client_id = body.get("client_id")
                if not client_id:
                    async with statsd() as s:
                        s.increment(
                            f"authentication.failed,reason=missing_token,event={self.consumer.event.pk}"
                        )
                    await self.consumer.send_error(code="auth.missing_id_or_token")
                    return
                kwargs["client_id"] = client_id
                kwargs["is_organizer"] = False
                if "invite_token" in body:
                    kwargs["invite_token"] = body.get("invite_token")
        else:
            try:
                # decode_token may read event.settings (DB-backed) when JWT_secrets are unset
                token = await database_sync_to_async(
                    self.consumer.event.decode_token
                )(body["token"], allow_raise=True)
            except jwt.exceptions.ExpiredSignatureError:
                async with statsd() as s:
                    s.increment(
                        f"authentication.failed,reason=expired_token,event={self.consumer.event.pk}"
                    )
                log_event('video', 'live.auth', OUTCOME_FAILURE, error_code='expired_token', event_id=getattr(self.consumer.event, 'pk', None))
                await self.consumer.send_error(code="auth.expired_token")
                return
            except jwt.exceptions.InvalidTokenError:
                async with statsd() as s:
                    s.increment(
                        f"authentication.failed,reason=invalid_token,event={self.consumer.event.pk}"
                    )
                log_event('video', 'live.auth', OUTCOME_FAILURE, error_code='invalid_token', event_id=getattr(self.consumer.event, 'pk', None))
                await self.consumer.send_error(code="auth.invalid_token")
                return

            from eventyay.eventyay_common.video.traits_sync import is_organizer_token_traits

            token_traits = token.get("traits") or []
            token_has_organizer = is_organizer_token_traits(self.consumer.event.slug, token_traits)
            kwargs["token"] = token
            # Only grant organizer mode to tokens if requested in organizer area AND holding organizer traits
            kwargs["is_organizer"] = bool(is_organizer_requested and token_has_organizer)

        try:
            login_result = await database_sync_to_async(login)(**kwargs)
        except AuthError as e:
            async with statsd() as s:
                s.increment(
                    f"authentication.failed,reason=denied,event={self.consumer.event.pk}"
                )
            await self.consumer.send_error(code=e.code)
            return

        self.consumer.user = login_result.user
        self.consumer.is_organizer = bool(kwargs.get("is_organizer", False))
        platform_user = kwargs.get("platform_user")
        self.consumer.platform_user = platform_user
        self.consumer.platform_user_id = getattr(platform_user, "pk", None) if platform_user else None
        self.consumer.session_key = kwargs.get("session_key")
        self.consumer.platform_auth_checked = True
        self._current_view = login_result.view

        live_features = (getattr(self.consumer.event, "config", None) or {}).get("live_features", {})
        if self.consumer.user.type == User.UserType.KIOSK and not live_features.get("kiosks", False):
            log_event('video', 'live.auth', OUTCOME_FAILURE, error_code='kiosks_disabled', event_id=getattr(self.consumer.event, 'pk', None))
            await self.consumer.send_error(code="kiosks.disabled", message="Kiosks are currently disabled.")
            return
        if settings.SENTRY_DSN:
            set_user({"id": str(self.consumer.user.id)})

        async with aredis() as redis:
            redis_read = await redis.hgetall(f"chat:read:{self.consumer.user.id}")
            read_pointers = {k.decode(): int(v.decode()) for k, v in redis_read.items()}

        await register_user_connection(
            self.consumer.user.id, self.consumer.channel_name
        )
        await self.consumer.send_json(
            [
                "authenticated",
                {
                    "user.config": await database_sync_to_async(self.consumer.user.serialize_public)(
                        trait_badges_map=self._event_config().get(
                            "trait_badges_map"
                        ),
                        include_client_state=True,
                        include_personal_data=True,
                    ),
                    "event.config": login_result.event_config,
                    "chat.channels": login_result.chat_channels,
                    "chat.read_pointers": read_pointers,
                    "chat.notification_counts": login_result.chat_notification_counts,
                    "announcements": (
                        await get_announcements(
                            event=self.consumer.event.id, moderator=False
                        )
                        if announcements_enabled(login_result.event_config)
                        else []
                    ),
                },
            ]
        )
        self.consumer.known_room_id_cache = {
            r["id"] for r in login_result.event_config["rooms"]
        }

        await self.consumer.channel_layer.group_add(
            GROUP_USER.format(id=self.consumer.user.id),
            self.consumer.channel_name,
        )
        await self.consumer.channel_layer.group_add(
            GROUP_EVENT.format(id=self.consumer.event.id),
            self.consumer.channel_name,
        )

        if not await self.consumer.event.has_permission_async(
            user=self.consumer.user,
            permission=Permission.EVENT_CONNECTIONS_UNLIMITED,
        ):
            await self._enforce_connection_limit()

        await ChatService(self.consumer.event).enforce_forced_joins(self.consumer.user)

        async with statsd() as s:
            s.increment(f"authentication.completed,event={self.consumer.event.pk}")

        if self._event_config().get("pretalx", {}).get("conftool"):
            async with aredis() as redis:
                # This is a very hacky replacement of a cronjob. The main advantage is that it will only run while
                # the event is in use and stop running after the event. Let's see how it works out in the real event.
                if await redis.set(
                    f"conftool:update.triggered:{self.consumer.event.pk}",
                    "yes",
                    ex=300,
                    nx=True,
                ):
                    await sync_to_async(conftool_update_schedule.apply_async)(
                        kwargs={"event": str(self.consumer.event.id)}
                    )

    async def _enforce_connection_limit(self):
        event_cfg = self._event_config()
        event_limit = event_cfg.get("connection_limit")

        def _get_global_limit():
            try:
                gs = GlobalSettingsObject()
                return gs.settings.get("video_max_connections_per_user", as_type=int, default=0)
            except (DatabaseError, ValueError, TypeError):
                logger.exception("Failed to load video_max_connections_per_user global setting")
                return 0

        global_limit = await database_sync_to_async(_get_global_limit)()

        if global_limit and global_limit > 0:
            if event_limit is not None and event_limit > 0:
                connection_limit = min(event_limit, global_limit)
            else:
                connection_limit = global_limit
        else:
            connection_limit = event_limit if (event_limit is not None and event_limit > 0) else 0

        if not connection_limit:
            return

        message = {"type": "connection.replaced"}

        if settings.REDIS_USE_PUBSUB:
            async with aredis() as redis:
                key = f"connections.list.user:{self.consumer.user.id}"
                channels_to_drop = await redis.eval(
                    DROP_EXCESS_CHANNELS_LUA, 1, key, connection_limit
                )
                for c in (channels_to_drop or []):
                    channel_name = c.decode() if isinstance(c, bytes) else str(c)
                    await self.consumer.channel_layer.send(channel_name, message)
        else:
            channel_names = []
            group = GROUP_USER.format(id=self.consumer.user.id)
            cl = self.consumer.channel_layer
            key = cl._group_key(group)
            async with cl.connection(cl.consistent_hash(group)) as connection:
                # Discard old channels based on group_expiry
                await connection.zremrangebyscore(
                    key, min=0, max=int(time.time()) - cl.group_expiry
                )
                channel_names += [
                    x.decode("utf8") for x in await connection.zrange(key, 0, -1)
                ]

            if len(channel_names) <= connection_limit:
                return

            num_to_drop = len(channel_names) - connection_limit
            channels_to_drop = channel_names[:num_to_drop]

            (
                connection_to_channel_keys,
                channel_keys_to_message,
                channel_keys_to_capacity,
            ) = cl._map_channel_keys_to_connection(channels_to_drop, message)

            for (
                connection_index,
                channel_redis_keys,
            ) in connection_to_channel_keys.items():
                group_send_lua = """
                    local current_time = ARGV[#ARGV - 1]
                    local expiry = ARGV[#ARGV]
                    for i=1,#KEYS do
                        redis.call('ZADD', KEYS[i], current_time, ARGV[i])
                        redis.call('EXPIRE', KEYS[i], expiry)
                    end
                    """

                args = [
                    channel_keys_to_message[channel_key]
                    for channel_key in channel_redis_keys
                ]
                args += [int(time.time()), cl.expiry]
                async with cl.connection(connection_index) as connection:
                    await connection.eval(
                        group_send_lua,
                        len(channel_redis_keys),
                        *channel_redis_keys,
                        *args,
                    )

    @command("update")
    @require_event_permission(Permission.EVENT_VIEW)
    async def update(self, body):
        user = await database_sync_to_async(update_user)(
            self.consumer.event.id,
            self.consumer.user.id,
            data=body,
            is_admin=False,
            serialize=False,
            by_user=self.consumer.user,
        )
        self.consumer.user = user
        # Other tabs get user.updated below; this socket is skipped, so it learns its masked view here.
        await self.consumer.send_success(
            {"public_preview": profile_for_public_display(user.profile, user.id)}
        )
        await user_broadcast(
            "user.updated",
            video_broadcast_payload(
                user,
                user.serialize_public(
                    trait_badges_map=self._event_config().get("trait_badges_map"),
                    include_client_state=True,
                ),
            ),
            user.pk,
            self.consumer.socket_id,
        )
        await self.consumer.user.refresh_from_db_if_outdated(allowed_age=0)
        await ChatService(self.consumer.event).enforce_forced_joins(self.consumer.user)

    @event("public_profile.changed")
    async def push_public_profile_changed(self, body):
        # Only the id is sent; clients refetch with their own permissions applied.
        await self.consumer.send_json(["user.public_profile.changed", {"id": body["id"]}])

    @command("set_publicly_visible")
    @require_event_permission(Permission.EVENT_VIEW)
    async def set_publicly_visible(self, body):
        """Set the user's visibility from within the video platform.

        ``visibility`` (public, anonymous or private) takes precedence over the
        legacy ``show_publicly`` boolean, which older clients still send.
        """
        body = body or {}
        visibility = body.get("visibility")
        show_publicly = body.get("show_publicly")
        if visibility is not None:
            if not isinstance(visibility, str) or visibility not in VISIBILITY_VALUES:
                await self.consumer.send_error(code="user.set_publicly_visible.invalid")
                return
            show_publicly = show_publicly_for_visibility(visibility)
        elif not isinstance(show_publicly, bool):
            await self.consumer.send_error(code="user.set_publicly_visible.invalid")
            return

        old_show_publicly = bool(self.consumer.user.show_publicly)

        def _save_and_collect_room_targets(user, value, previous):
            user.show_publicly = value
            publish_video_visibility(user, visibility=visibility)
            return video_visibility_room_messages(user, previous)

        room_targets = await database_sync_to_async(_save_and_collect_room_targets)(
            self.consumer.user, show_publicly, old_show_publicly
        )

        if room_targets:
            from eventyay.features.live.channels import GROUP_ROOM_VIEWERS

            for notice in room_targets:
                for room_id in notice["room_ids"]:
                    if show_publicly:
                        message = {
                            "type": "room.viewer.added",
                            "user": notice["user"],
                            "_show_publicly": True,
                            "_room": room_id,
                        }
                    else:
                        message = {
                            "type": "room.viewer.removed",
                            "user_id": notice["user_id"],
                            "_show_publicly": False,
                            "_visibility_changed": True,
                            "_room": room_id,
                        }
                    if notice.get("profile_revision") is not None:
                        message["profile_revision"] = notice["profile_revision"]
                    try:
                        await self.consumer.channel_layer.group_send(
                            GROUP_ROOM_VIEWERS.format(id=room_id),
                            message,
                        )
                    except (RedisError, ChannelFull, OSError):
                        logger.warning(
                            "Could not notify room %s of a visibility change",
                            room_id,
                        )

        await self.consumer.send_success(
            {
                "show_publicly": show_publicly,
                "visibility": resolve_visibility(self.consumer.user.profile),
                "public_preview": profile_for_public_display(
                    self.consumer.user.profile, self.consumer.user.id
                ),
            }
        )

    @command("admin.update")
    @require_event_permission(Permission.EVENT_USERS_MANAGE)
    async def admin_update(self, body):
        user = await database_sync_to_async(update_user)(
            self.consumer.event.id,
            body.pop("id"),
            data=body,
            is_admin=True,
            serialize=False,
            by_user=self.consumer.user,
        )
        await user_broadcast(
            "user.updated",
            video_broadcast_payload(
                user,
                user.serialize_public(
                    trait_badges_map=self._event_config().get("trait_badges_map"),
                    include_client_state=user.type == User.UserType.KIOSK,
                ),
            ),
            user.pk,
            self.consumer.socket_id,
        )
        await self.consumer.send_success()

    @command("fetch")
    @require_event_permission(Permission.EVENT_VIEW)
    async def fetch(self, body):
        admin = await self._include_admin_user_info()
        if "ids" in body:
            users = await get_public_users(
                self.consumer.event.id,
                ids=body.get("ids")[:100],
                include_admin_info=admin,
                trait_badges_map=self._event_config().get("trait_badges_map"),
            )
            await self.consumer.send_success({u["id"]: u for u in users})
        elif "pretalx_ids" in body:
            users = await get_public_users(
                self.consumer.event.id,
                pretalx_ids=body.get("pretalx_ids")[:100],
                include_admin_info=admin,
                trait_badges_map=self._event_config().get("trait_badges_map"),
            )
            await self.consumer.send_success({u["pretalx_id"]: u for u in users})
        else:
            user = await get_public_user(
                self.consumer.event.id,
                body.get("id"),
                include_admin_info=admin,
                trait_badges_map=self._event_config().get("trait_badges_map"),
            )
            if user:
                await self.consumer.send_success(user)
            else:
                await self.consumer.send_error(code="user.not_found")

    async def dispatch_disconnect(self, close_code):
        if self.consumer.user:
            await self.consumer.channel_layer.group_discard(
                GROUP_USER.format(id=self.consumer.user.id),
                self.consumer.channel_name,
            )
            await self.consumer.channel_layer.group_discard(
                GROUP_EVENT.format(id=self.consumer.event.id),
                self.consumer.channel_name,
            )
            await unregister_user_connection(
                self.consumer.user.id, self.consumer.channel_name
            )
        if self._current_view and self.consumer.event:
            await database_sync_to_async(end_view)(
                self._current_view,
                delete=not self._event_config().get("track_event_views", True),
            )

    @command("list")
    @require_event_permission(Permission.EVENT_USERS_LIST)
    async def list(self, body):
        body = body or {}
        if body.get("type") == User.UserType.KIOSK:
            live_features = (getattr(self.consumer.event, "config", None) or {}).get("live_features", {})
            if not live_features.get("kiosks", False):
                await self.consumer.send_error(code="kiosks.disabled", message="Kiosks are currently disabled.")
                return
        users = await get_public_users(
            self.consumer.event.pk,
            include_admin_info=await self._include_admin_user_info(),
            type=body.get("type", User.UserType.PERSON),
            include_banned=not body
            or body.get("include_banned", True)
            and await self.consumer.event.has_permission_async(
                user=self.consumer.user,
                permission=Permission.EVENT_USERS_MANAGE,
            ),
            trait_badges_map=self._event_config().get("trait_badges_map"),
        )
        if body.get("type") == User.UserType.KIOSK and users:
            can_launch = await self.consumer.event.has_permission_async(
                user=self.consumer.user,
                permission=Permission.EVENT_KIOSKS_MANAGE,
            )
            if can_launch:
                users = await database_sync_to_async(attach_kiosk_launch_tokens)(
                    self.consumer.event,
                    users,
                )
        await self.consumer.send_success({"results": users})

    @command("list.search")
    async def user_list(self, body):
        list_conf = self._event_config().get("user_list", {})
        page_size = list_conf.get("page_size", 20)
        search_min_chars = list_conf.get("search_min_chars", 0)
        badge = body.get("badge")
        search_fields = []
        if len(body["search_term"]) < search_min_chars and not badge:
            result = {
                "results": [],
                "isLastPage": True,
                "minimumSearchChars": search_min_chars,
            }
        else:
            result = await list_users(
                event_id=self.consumer.event.id,
                page=body["page"],
                page_size=page_size,
                search_term=body["search_term"],
                badge=badge,
                search_fields=search_fields,
                include_admin_info=await self._include_admin_user_info(),
                include_banned=body.get("include_banned", True)
                and await self.consumer.event.has_permission_async(
                    user=self.consumer.user,
                    permission=Permission.EVENT_USERS_MANAGE,
                ),
                trait_badges_map=self._event_config().get("trait_badges_map"),
                include_private=await self.consumer.event.has_organizer_role_async(
                    user=self.consumer.user,
                ),
                requesting_user=self.consumer.user,
                event=self.consumer.event,
            )
        await self.consumer.send_success(result)

    @command("list.table")
    @require_event_permission(Permission.EVENT_USERS_LIST)
    async def user_table(self, body):
        body = body if isinstance(body, dict) else {}
        result = await list_users_table(
            self.consumer.event.id,
            page=body.get("page", 1),
            page_size=body.get("page_size"),
            search=str(body.get("search") or "").strip(),
            order_by=body.get("order_by"),
            order=body.get("order", "desc"),
            trait_badges_map=self._event_config().get("trait_badges_map"),
            include_banned=await self.consumer.event.has_permission_async(
                user=self.consumer.user,
                permission=Permission.EVENT_USERS_MANAGE,
            ),
            include_private=await self.consumer.event.has_organizer_role_async(
                user=self.consumer.user,
            ),
        )
        await self.consumer.send_success(result)

    @command("delete")
    @require_event_permission(Permission.EVENT_USERS_MANAGE)
    async def delete(self, body):
        if body.get("id") == str(self.consumer.user.id):
            await self.consumer.send_error(code="user.delete.self")
            return
        ok = await delete_user(
            self.consumer.event, body.get("id"), by_user=self.consumer.user
        )
        if ok:
            await self.consumer.send_success({})
            # Force user browser to reload instead of drop to kick out of e.g. BBB sessions
            await self.consumer.channel_layer.group_send(
                GROUP_USER.format(id=body.get("id")),
                {"type": "connection.reload"},
            )
        else:
            await self.consumer.send_error(code="user.not_found")

    @command("ban")
    @require_event_permission(Permission.EVENT_USERS_MANAGE)
    async def ban(self, body):
        if body.get("id") == str(self.consumer.user.id):
            await self.consumer.send_error(code="user.ban.self")
            return
        ok = await set_user_banned(
            self.consumer.event, body.get("id"), by_user=self.consumer.user
        )
        if ok:
            await self.consumer.send_success({})
            # Force user browser to reload instead of drop to kick out of e.g. BBB sessions
            await self.consumer.channel_layer.group_send(
                GROUP_USER.format(id=body.get("id")),
                {"type": "connection.reload"},
            )
        else:
            await self.consumer.send_error(code="user.not_found")

    @command("silence")
    @require_event_permission(Permission.EVENT_USERS_MANAGE)
    async def silence(self, body):
        if body.get("id") == str(self.consumer.user.id):
            await self.consumer.send_error(code="user.silence.self")
            return
        ok = await set_user_silenced(
            self.consumer.event, body.get("id"), by_user=self.consumer.user
        )
        if ok:
            await self.consumer.send_success({})
            # Force user browser to reload instead of drop to kick out of e.g. BBB sessions
            await self.consumer.channel_layer.group_send(
                GROUP_USER.format(id=body.get("id")),
                {"type": "connection.reload"},
            )
        else:
            await self.consumer.send_error(code="user.not_found")

    @command("reactivate")
    @require_event_permission(Permission.EVENT_USERS_MANAGE)
    async def reactivate(self, body):
        if body.get("id") == str(self.consumer.user.id):
            await self.consumer.send_error(code="user.reactivate.self")
            return
        ok = await set_user_free(
            self.consumer.event,
            body.get("id"),
            by_user=self.consumer.user,
        )
        if ok:
            await self.consumer.send_success({})
        else:
            await self.consumer.send_error(code="user.not_found")

    @command("block")
    async def block(self, body):
        if body.get("id") == str(self.consumer.user.id):
            await self.consumer.send_error(code="user.block.self")
            return
        ok = await block_user(
            self.consumer.event,
            self.consumer.user,
            body.get("id"),
        )
        if ok:
            await self.consumer.send_success({})
        else:
            await self.consumer.send_error(code="user.not_found")

    @command("unblock")
    async def unblock(self, body):
        if body.get("id") == str(self.consumer.user.id):
            await self.consumer.send_error(code="user.unblock.self")
            return
        ok = await unblock_user(
            self.consumer.event,
            self.consumer.user,
            body.get("id"),
        )
        if ok:
            await self.consumer.send_success({})
        else:
            await self.consumer.send_error(code="user.not_found")

    @command("list.blocked")
    async def list_blocked(self, body):
        users = await get_blocked_users(
            self.consumer.user,
            self.consumer.event,
        )
        await self.consumer.send_success({"users": users})

    @command("online_status")
    @require_event_permission(Permission.EVENT_VIEW)
    async def online_state(self, body):
        resp = {i: (await get_user_connection_count(i)) > 0 for i in body.get("ids")}
        await self.consumer.send_success(resp)

    @command("kiosk.create")
    @require_event_permission(Permission.EVENT_KIOSKS_MANAGE)
    async def kiosk_create(self, body):
        live_features = (getattr(self.consumer.event, "config", None) or {}).get("live_features", {})
        if not live_features.get("kiosks", False):
            await self.consumer.send_error(code="kiosks.disabled", message="Kiosks are currently disabled.")
            return

        uid = str(uuid.uuid4())

        @database_sync_to_async
        def create_user():
            user = User.objects.create(
                type=User.UserType.KIOSK,
                token_id=uid,
                event=self.consumer.event,
                show_publicly=False,
                profile=(
                    body["profile"] if isinstance(body.get("profile"), dict) else {}
                ),
                traits=[],
            )
            user.event_grants.create(event=self.consumer.event, role="__kiosk")
            return user

        user = await create_user()

        await self.consumer.send_success({"user": str(user.pk)})

    @command("kiosk.fetch")
    @require_event_permission(Permission.EVENT_KIOSKS_MANAGE)
    async def kiosk_fetch(self, body):
        live_features = (getattr(self.consumer.event, "config", None) or {}).get("live_features", {})
        if not live_features.get("kiosks", False):
            await self.consumer.send_error(code="kiosks.disabled", message="Kiosks are currently disabled.")
            return

        @database_sync_to_async
        def get_user(uid):
            user = get_user_by_id(self.consumer.event.pk, uid)
            if not user or user.type != User.UserType.KIOSK:
                return None
            user = user.serialize_public(
                include_admin_info=True,
                trait_badges_map=None,
                include_client_state=True,
            )
            user["token"] = issue_kiosk_login_token(self.consumer.event, user.get("token_id"))
            return user

        user = await get_user(body.get("id"))
        if user:
            await self.consumer.send_success(user)
        else:
            await self.consumer.send_error(code="user.not_found")

    @command("kiosk.update")
    @require_event_permission(Permission.EVENT_KIOSKS_MANAGE)
    async def kiosk_update(self, body):
        """Update a kiosk user profile (slides, room, display name, etc.)."""
        live_features = (getattr(self.consumer.event, "config", None) or {}).get("live_features", {})
        if not live_features.get("kiosks", False):
            await self.consumer.send_error(code="kiosks.disabled", message="Kiosks are currently disabled.")
            return

        kiosk_id = body.get("id")
        profile = body.get("profile")
        if not kiosk_id or not isinstance(profile, dict):
            await self.consumer.send_error(code="auth.invalid_input")
            return

        @database_sync_to_async
        def load_kiosk(uid):
            user = get_user_by_id(self.consumer.event.pk, uid)
            if not user or user.type != User.UserType.KIOSK:
                return None
            return user

        kiosk_user = await load_kiosk(kiosk_id)
        if not kiosk_user:
            await self.consumer.send_error(code="user.not_found")
            return

        user = await database_sync_to_async(update_user)(
            self.consumer.event.id,
            kiosk_id,
            data={"profile": profile},
            is_admin=True,
            serialize=False,
            by_user=self.consumer.user,
        )
        await user_broadcast(
            "user.updated",
            video_broadcast_payload(
                user,
                user.serialize_public(
                    trait_badges_map=self._event_config().get("trait_badges_map"),
                    include_client_state=True,
                ),
            ),
            user.pk,
            self.consumer.socket_id,
        )
        await self.consumer.send_success()
