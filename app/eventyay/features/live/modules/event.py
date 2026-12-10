import logging
import time

from asgiref.sync import sync_to_async
from celery.result import AsyncResult
from channels.db import database_sync_to_async
from django_scopes import scope

from eventyay.core.permissions import Permission
from eventyay.base.services.event import (
    _config_serializer,
    generate_tokens,
    get_audit_log,
    get_event_config_for_user,
    notify_schedule_change,
    notify_event_change,
    save_event,
)
from eventyay.base.settings import is_video_provider_enabled_for_organizer

is_video_provider_enabled_for_organizer_async = database_sync_to_async(
    is_video_provider_enabled_for_organizer
)


@database_sync_to_async
def _get_serialized_config(event):
    with scope(event=event):
        return _config_serializer(event).data


@database_sync_to_async
def _validate_event_config(event, body):
    with scope(event=event):
        old = _config_serializer(event).data
        s = _config_serializer(event, data=body, partial=True)
        is_valid = s.is_valid()
        return old, is_valid, (s.validated_data if is_valid else None), (s.errors if not is_valid else None)

from eventyay.features.analytics.graphs.tasks import (
    generate_attendee_list,
    generate_attendee_session_list,
    generate_chat_history,
    generate_poll_history,
    generate_question_history,
    generate_report,
    generate_room_views,
    generate_session_views,
    generate_views,
)
from eventyay.features.importers.tasks import conftool_update_schedule
from eventyay.features.live.decorators import command, event, require_event_permission
from eventyay.features.live.modules.base import BaseModule
from eventyay.base.operational_logging import OUTCOME_FAILURE, OUTCOME_SUCCESS, is_safe_identifier, log_event

logger = logging.getLogger(__name__)

CLIENT_LOG_ACTIONS = frozenset(
    {
        'iframe.load',
        'iframe.error',
        'ws.connect',
        'ws.close',
        'ws.error',
        'bbb.join',
        'jitsi.join',
        'janus.connect',
        'janus.fail',
        'zoom.sdk',
        'hls.error',
        'upload',
        'whep.connect',
        'interpretation.token',
        'interpretation.config',
        'schedule.fav',
        'schedule.save',
        'schedule.fetch',
        'stream.poll',
        'stream.schedule',
        'bbb.recordings',
        'captions.ws',
    }
)


class EventModule(BaseModule):
    prefix = "event"

    @event("update", refresh_user=True)
    async def push_event_update(self, body):
        self.consumer.room_cache.clear()
        # Refresh event data from database to ensure we have the latest configuration
        await database_sync_to_async(self.consumer.event.refresh_from_db)()
        event_config = await database_sync_to_async(get_event_config_for_user)(
            self.consumer.event,
            self.consumer.user,
        )
        self.consumer.known_room_id_cache = {r["id"] for r in event_config["rooms"]}
        await self.consumer.send_json(["event.updated", event_config])

    @command("client_log")
    async def client_log(self, body):
        if not self.consumer.user or not isinstance(body, dict):
            await self.consumer.send_success({"ok": False})
            return
        now = time.monotonic()
        recent = [stamp for stamp in getattr(self.consumer, "_client_log_times", []) if now - stamp < 60]
        if len(recent) >= 20:
            await self.consumer.send_success({"ok": False, "error_code": "rate_limited"})
            return
        recent.append(now)
        self.consumer._client_log_times = recent
        action = body.get("action")
        if action not in CLIENT_LOG_ACTIONS:
            await self.consumer.send_success({"ok": False})
            return
        outcome = body.get("outcome")
        if outcome not in (OUTCOME_SUCCESS, OUTCOME_FAILURE):
            outcome = OUTCOME_FAILURE
        error_code = body.get("error_code")
        backend = body.get("backend")
        log_event("video", "client.%s" % action, outcome, error_code=error_code if is_safe_identifier(error_code) else None, backend=backend if is_safe_identifier(backend) else None, event_id=getattr(self.consumer.event, "pk", None), user_id=getattr(self.consumer.user, "pk", None))
        await self.consumer.send_success({"ok": True})

    @event("schedule.update", refresh_user=True)
    async def push_schedule_update(self, body):
        # Refresh event data from database to ensure we have the latest configuration
        await database_sync_to_async(self.consumer.event.refresh_from_db)()
        await self.consumer.send_json(
            [
                "event.schedule.updated",
                self.consumer.event.config.get("pretalx", {}),
            ]
        )

    @event("user_count_change")
    async def push_user_count_change(self, body):
        if body["room"] not in self.consumer.known_room_id_cache:
            # no permission to see this room, ignore
            return
        await self.consumer.send_json(
            [
                "event.user_count_change",
                {
                    "room": body["room"],
                    "users": body["users"],
                },
            ]
        )

    @command("config.get")
    @require_event_permission(
        [
            Permission.EVENT_UPDATE,
            Permission.EVENT_ROOMS_CREATE_STAGE,
            Permission.EVENT_ROOMS_CREATE_BBB,
        ]
    )
    async def config_get(self, body):
        data = await _get_serialized_config(self.consumer.event)
        for prov, def_key in (
            ("bbb", "bbb_defaults"),
            ("zoom", "zoom_defaults"),
            ("jitsi", "jitsi_defaults"),
            ("janus", "janus_defaults"),
        ):
            if not await is_video_provider_enabled_for_organizer_async(prov):
                data.pop(def_key, None)

        has_general_update = await self.consumer.event.has_permission_async(
            user=self.consumer.user, permission=Permission.EVENT_UPDATE
        )
        if not has_general_update:
            data.pop("conftool_password", None)
        await self.consumer.send_success(data)

    @command("config.patch")
    @require_event_permission(
        [
            Permission.EVENT_UPDATE,
            Permission.EVENT_ROOMS_CREATE_STAGE,
            Permission.EVENT_ROOMS_CREATE_BBB,
        ]
    )
    async def config_patch(self, body):
        # Staff Video permissions are assigned only via Organizer → Teams.
        # Reject in-video role/trait editing so the Teams dashboard stays authoritative.
        blocked = [key for key in ("roles", "trait_grants") if key in body]
        if blocked:
            log_event('video', 'event.config', OUTCOME_FAILURE, error_code='permission_managed_externally', event_id=getattr(self.consumer.event, 'pk', None), user_id=getattr(self.consumer.user, 'pk', None))
            await self.consumer.send_error(
                code="config.permission_managed_externally",
                details={
                    key: (
                        "Video staff permissions and role grants are managed in "
                        "Organizer → Teams, not in the Video UI."
                    )
                    for key in blocked
                },
            )
            return

        for prov, def_key in (
            ("bbb", "bbb_defaults"),
            ("zoom", "zoom_defaults"),
            ("jitsi", "jitsi_defaults"),
            ("janus", "janus_defaults"),
        ):
            if def_key in body and not await is_video_provider_enabled_for_organizer_async(prov):
                log_event('video', 'event.config', OUTCOME_FAILURE, error_code='provider_disabled', event_id=getattr(self.consumer.event, 'pk', None), user_id=getattr(self.consumer.user, 'pk', None))
                await self.consumer.send_error(
                    code="provider.disabled",
                    message=f"Video provider '{prov}' is disabled by platform administrator.",
                )
                return

        has_general_update = await self.consumer.event.has_permission_async(
            user=self.consumer.user, permission=Permission.EVENT_UPDATE
        )
        if not has_general_update:
            allowed_keys = set()
            if await self.consumer.event.has_permission_async(
                user=self.consumer.user, permission=Permission.EVENT_ROOMS_CREATE_STAGE
            ):
                allowed_keys.update({"video_player", "videoPlayer"})
            if await self.consumer.event.has_permission_async(
                user=self.consumer.user, permission=Permission.EVENT_ROOMS_CREATE_BBB
            ):
                allowed_keys.add("bbb_defaults")
                allowed_keys.add("zoom_defaults")
                allowed_keys.add("janus_defaults")
            if await self.consumer.event.has_permission_async(
                user=self.consumer.user, permission=Permission.EVENT_ROOMS_CREATE_JITSI
            ):
                allowed_keys.add("jitsi_defaults")
            body = {k: v for k, v in body.items() if k in allowed_keys}

        if "track_video_event_views" in body and "track_event_views" not in body:
            body["track_event_views"] = body["track_video_event_views"]
        elif "track_world_views" in body and "track_event_views" not in body:
            body["track_event_views"] = body["track_world_views"]

        old, is_valid, validated_data, errors = await _validate_event_config(self.consumer.event, body)
        if is_valid:
            config_fields = (
                "date_locale",
                "connection_limit",
                "bbb_defaults",
                "jitsi_defaults",
                "janus_defaults",
                "zoom_defaults",
                "pretalx",
                "video_player",
                "videoPlayer",
                "track_room_views",
                "track_event_views",
                "live_features",
                "onsite_traits",
                "conftool_url",
                "conftool_password",
            )
            model_fields = {
                "title": "name",
                "locale": "locale",
                "timezone": "timezone",
            }
            update_fields = set()

            for incoming, target in model_fields.items():
                if incoming in body:
                    setattr(self.consumer.event, target, validated_data[incoming])
                    update_fields.add(target)

            for f in config_fields:
                if f in body:
                    if f == "live_features":
                        value = {**(self.consumer.event.config.get(f) or {}), **{
                            key: value for key, value in validated_data[f].items() if key != "announcements"
                        }}
                    else:
                        value = validated_data[f]
                    self.consumer.event.config[f] = value
                    update_fields.add("config")

            await database_sync_to_async(self.consumer.event.save)(
                update_fields=list(update_fields)
            )
            new = await save_event(
                self.consumer.event,
                list(update_fields),
                by_user=self.consumer.user,
                old_data=old,
            )
            for prov, def_key in (
                ("bbb", "bbb_defaults"),
                ("zoom", "zoom_defaults"),
                ("jitsi", "jitsi_defaults"),
                ("janus", "janus_defaults"),
            ):
                if not await is_video_provider_enabled_for_organizer_async(prov):
                    new.pop(def_key, None)

            await self.consumer.send_success(new)
            await notify_event_change(self.consumer.event.id)

            if "conftool_url" in body:
                await sync_to_async(conftool_update_schedule.apply_async)(
                    kwargs={"event": str(self.consumer.event.id)}
                )
            if old["pretalx"] != new["pretalx"]:
                await notify_schedule_change(event_id=self.consumer.event.id)
        else:
            log_event('video', 'event.config', OUTCOME_FAILURE, error_code='config_invalid', event_id=getattr(self.consumer.event, 'pk', None), user_id=getattr(self.consumer.user, 'pk', None))
            await self.consumer.send_error(
                code="config.invalid",
                details=errors,
            )

    @command("tokens.generate")
    @require_event_permission(Permission.EVENT_UPDATE)
    async def tokens_generate(self, body):
        result = await generate_tokens(
            self.consumer.event,
            body["number"],
            body["traits"],
            body["days"],
            by_user=self.consumer.user,
            long=body.get("long") or False,
        )
        await self.consumer.send_success({"results": result})

    @command("auditlog.list")
    @require_event_permission(Permission.EVENT_UPDATE)
    async def auditlog_get(self, body):
        if body is not None and not isinstance(body, dict):
            await self.consumer.send_error("command.error", "Invalid request body")
            return
        body = body or {}
        search = body.get("search") or body.get("search_term") or ""
        result = await get_audit_log(
            self.consumer.event,
            page=body.get("page", 1),
            page_size=body.get("page_size", 50),
            search=search,
            order=body.get("order", "desc"),
        )
        await self.consumer.send_success(result)

    @command("report.generate.roomviews")
    @require_event_permission(Permission.EVENT_GRAPHS)
    async def roomviews_generate(self, body):
        result = await sync_to_async(generate_room_views.apply_async)(
            kwargs={"event": str(self.consumer.event.id), "input": body}
        )
        await self.consumer.send_success({"resultid": str(result.id)})

    @command("report.generate.sessionviews")
    @require_event_permission(Permission.EVENT_GRAPHS)
    async def sessionviews_generate(self, body):
        result = await sync_to_async(generate_session_views.apply_async)(
            kwargs={"event": str(self.consumer.event.id), "input": body}
        )
        await self.consumer.send_success({"resultid": str(result.id)})

    @command("report.generate.views")
    @require_event_permission(Permission.EVENT_GRAPHS)
    async def views_generate(self, body):
        result = await sync_to_async(generate_views.apply_async)(
            kwargs={"event": str(self.consumer.event.id), "input": body}
        )
        await self.consumer.send_success({"resultid": str(result.id)})

    @command("report.generate.summary")
    @require_event_permission(Permission.EVENT_GRAPHS)
    async def report_generate(self, body):
        result = await sync_to_async(generate_report.apply_async)(
            kwargs={"event": str(self.consumer.event.id), "input": body}
        )
        await self.consumer.send_success({"resultid": str(result.id)})

    @command("report.generate.question_history")
    @require_event_permission(
        Permission.EVENT_UPDATE
    )
    async def question_history_generate(self, body):
        result = await sync_to_async(generate_question_history.apply_async)(
            kwargs={"event": str(self.consumer.event.id), "input": body}
        )
        await self.consumer.send_success({"resultid": str(result.id)})

    @command("report.generate.poll_history")
    @require_event_permission(Permission.EVENT_UPDATE)
    async def question_poll_generate(self, body):
        result = await sync_to_async(generate_poll_history.apply_async)(
            kwargs={"event": str(self.consumer.event.id), "input": body}
        )
        await self.consumer.send_success({"resultid": str(result.id)})

    @command("report.generate.chat_history")
    @require_event_permission(Permission.EVENT_UPDATE)
    async def chat_history_generate(self, body):
        result = await sync_to_async(generate_chat_history.apply_async)(
            kwargs={"event": str(self.consumer.event.id), "input": body}
        )
        await self.consumer.send_success({"resultid": str(result.id)})

    @command("report.generate.attendee_list")
    @require_event_permission(Permission.EVENT_GRAPHS)
    async def attendee_list_generate(self, body):
        result = await sync_to_async(generate_attendee_list.apply_async)(
            kwargs={"event": str(self.consumer.event.id), "input": body}
        )
        await self.consumer.send_success({"resultid": str(result.id)})

    @command("report.generate.attendee_session_list")
    @require_event_permission(Permission.EVENT_GRAPHS)
    async def attendee_session_list_generate(self, body):
        result = await sync_to_async(generate_attendee_session_list.apply_async)(
            kwargs={"event": str(self.consumer.event.id), "input": body}
        )
        await self.consumer.send_success({"resultid": str(result.id)})

    @sync_to_async
    def _get_task_result(self, taskid):
        r = AsyncResult(taskid)
        if not r.ready():
            return False, None
        if not r.successful():
            r.maybe_throw()
        return True, r.result

    @command("report.status")
    @require_event_permission(Permission.EVENT_GRAPHS)
    async def report_status(self, body):
        ready, result = await self._get_task_result(body.get("resultid"))
        if not ready:
            await self.consumer.send_success({"ready": ready})
        else:
            await self.consumer.send_success({"ready": ready, "result": result})
