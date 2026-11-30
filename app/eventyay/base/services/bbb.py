import asyncio
import hashlib
import logging
import random
import time
from datetime import datetime
from urllib.parse import urlencode, urljoin, urlparse

import aiohttp
from zoneinfo import ZoneInfo
from channels.db import database_sync_to_async
from django.conf import settings
from django.db import models, transaction
from django.db.models import Count, F, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils.html import escape
from lxml import etree
from yarl import URL

from eventyay.base.models import BBBCall, BBBServer
from eventyay.base.models.auth import public_profile
from eventyay.base.operational_logging import OUTCOME_FAILURE, OUTCOME_SUCCESS, log_event
from .video_server_routing import filter_servers_for_event, is_server_available_for_event


logger = logging.getLogger(__name__)


class BBBServerUnavailable(Exception):
    def __init__(self, *args):
        super().__init__(*args)
        log_event('video', 'connection.choose_server', OUTCOME_FAILURE, error_code='server_unavailable', backend='bbb')


def get_url(operation, params, base_url, secret):
    clean_base = (base_url or "").strip().rstrip("/")
    if clean_base.endswith("/api"):
        clean_base = clean_base[:-4]
    if not clean_base.endswith("/"):
        clean_base += "/"
    encoded = urlencode(params)
    payload = operation + encoded + secret
    checksum = hashlib.sha256(payload.encode()).hexdigest()
    return urljoin(
        clean_base, "api/" + operation + "?" + encoded + "&checksum=" + checksum
    )


def escape_name(name):
    # Some things break BBB apparently…
    return name.replace(":", "")


def get_absolute_presentation_url(presentation):
    """Return a BBB-downloadable absolute URL for an initial presentation."""
    presentation = presentation.strip()
    if not presentation:
        return ""
    return urljoin(settings.SITE_URL, presentation)


def get_presentation_xml(presentation):
    """Build BBB's initial-presentation XML with an absolute document URL."""
    presentation = get_absolute_presentation_url(presentation)
    return (
        '<modules><module name="presentation"><document url="{}" /></module></modules>'.format(
            escape(presentation)
        )
    )


def choose_server(event, room=None, prefer_server=None):
    servers = BBBServer.objects.filter(active=True)

    # If we're looking for a server to put a direct message on (no room), we'll take a server with
    # the lowest 'cost', which means it is least used *right now*.
    # If we're looking to place a room, this makes less sense since 95% of Eventyay rooms are created
    # *days* before their peak usage times. However, peak usage often coincides for rooms in the same
    # event, so we'll try to distribute them evenly.
    if not room:
        servers = (
            servers.filter(rooms_only=False)
            .annotate(relevant_cost=F("cost"))
            .order_by("relevant_cost")
        )
    else:
        servers = servers.annotate(
            relevant_cost=Coalesce(
                Subquery(
                    BBBCall.objects.filter(room__event=event, server_id=OuterRef("pk"))
                    .values("server_id")
                    .order_by()
                    .annotate(c=Count("server_id"))
                    .values("c"),
                    output_field=models.IntegerField(),
                ),
                0,
            )
        ).order_by("relevant_cost")

    search_order = []
    if prefer_server:
        matching_preferred = [
            s for s in servers.filter(url=prefer_server)
            if is_server_available_for_event(s, event)
        ]
        if matching_preferred:
            return random.choice(matching_preferred)

    search_order = filter_servers_for_event(servers, event)
    for qs in search_order:
        servers = list(qs)
        if not servers:
            continue

        # Servers are sorted by cost, let's do a random pick if we have multiple with the smallest cost
        smallest_cost = servers[0].relevant_cost
        server = random.choice([s for s in servers if s.relevant_cost == smallest_cost])

        if len(servers) > 1:
            # Usually, if there are multiple servers, a cron job should be set up to the bbb_update_cost management
            # command that calculates an actual cost function based on the server load (see there for a definition of
            # the cost function). However, if the cron job does not run (or does not run soon enough), this little
            # UPDATE statement will make sure we have a round-robin-like distribution among the servers by increasing
            # the cost value temporarily with every added meeting.
            BBBServer.objects.filter(pk=server.pk).update(cost=F("cost") + Value(10))
        return server


def choose_server_or_raise(event, room=None, prefer_server=None, call_id=None):
    server = choose_server(event=event, room=room, prefer_server=prefer_server)
    if server is None:
        context = f"room={room.pk}" if room else f"call={call_id}"
        message = f"No active BBB server available for event {event.pk} ({context})."
        logger.warning(message)
        raise BBBServerUnavailable(message)
    return server


@database_sync_to_async
@transaction.atomic
def get_create_params_for_call_id(call_id, record, user):
    try:
        call = BBBCall.objects.get(id=call_id, invited_members__in=[user])
        if not call.server.active:
            call.server = choose_server_or_raise(event=call.event, call_id=call.id)
            call.save(update_fields=["server"])
    except BBBCall.DoesNotExist:
        return None, None

    create_params = {
        "name": "Call",
        "meetingID": call.meeting_id,
        "attendeePW": call.attendee_pw,
        "moderatorPW": call.moderator_pw,
        "record": "true" if record else "false",
        "meta_Source": "eventyay",
        "meta_Call": str(call_id),
        "lockSettingsDisablePrivateChat": "true",
    }
    if call.voice_bridge:
        create_params["voiceBridge"] = call.voice_bridge
    if call.guest_policy:
        create_params["guestPolicy"] = call.guest_policy
    return create_params, call.server


@database_sync_to_async
def get_call_for_room(room):
    return BBBCall.objects.select_related("server").filter(room=room).first()


@database_sync_to_async
@transaction.atomic
def get_create_params_for_room(
    room, record, voice_bridge, guest_policy, prefer_server=None
):
    try:
        call = BBBCall.objects.get(room=room)
        if not call.server.active:
            call.server = choose_server_or_raise(event=room.event, room=room)
            call.save(update_fields=["server"])
        if call.guest_policy != guest_policy:
            call.guest_policy = guest_policy
            call.save(update_fields=["guest_policy"])
        if call.voice_bridge != voice_bridge:
            call.voice_bridge = voice_bridge
            call.save(update_fields=["voice_bridge"])
    except BBBCall.DoesNotExist:
        call = BBBCall.objects.create(
            room=room,
            event=room.event,
            server=choose_server_or_raise(
                event=room.event, room=room, prefer_server=prefer_server
            ),
            voice_bridge=voice_bridge,
            guest_policy=guest_policy,
        )
        if record:
            log_event(
                'video',
                'recording.start',
                OUTCOME_SUCCESS,
                event_id=getattr(room, 'event_id', None),
                object_id=getattr(room, 'pk', None),
                backend='bbb',
            )

    m = [m for m in room.module_config if m["type"] == "call.bigbluebutton"][0]
    config = m["config"]
    create_params = {
        "name": room.name or "Meeting",
        "meetingID": call.meeting_id,
        "attendeePW": call.attendee_pw,
        "moderatorPW": call.moderator_pw,
        "record": "true" if record else "false",
        "allowRequestsWithoutSession": "true",
        "meta_Source": "eventyay",
        "meta_Event": room.event_id,
        "meta_Room": str(room.id),
        "muteOnStart": ("true" if config.get("bbb_mute_on_start", False) else "false"),
        "lockSettingsDisablePrivateChat": (
            "true"
            if (room.event.config or {}).get("bbb_disable_privatechat", True)
            else "false"
        ),
        "lockSettingsDisableCam": (
            "true" if config.get("bbb_disable_cam", False) else "false"
        ),
        "lockSettingsDisablePublicChat": (
            "true" if config.get("bbb_disable_chat", False) else "false"
        ),
    }
    if call.voice_bridge:
        create_params["voiceBridge"] = call.voice_bridge
    if call.guest_policy:
        create_params["guestPolicy"] = call.guest_policy
    return create_params, call.server


class BBBService:
    def __init__(self, event):
        self.event = event

    def _log_bbb_result(self, operation, outcome, *, status=None, duration_ms=None, error_code=None):
        log_event('video', 'connection.%s' % operation, outcome, error_code=error_code, status=status, duration_ms=duration_ms, event_id=getattr(self.event, 'pk', None), backend='bbb')

    async def _get(self, url, timeout=30, disable_ssl=False):
        started = time.monotonic()
        duration_ms = 0
        try:
            ssl_opt = False if disable_ssl else None
            async with aiohttp.ClientSession() as session:
                async with session.get(URL(url, encoded=True), timeout=timeout, ssl=ssl_opt) as resp:
                    duration_ms = int((time.monotonic() - started) * 1000)
                    if resp.status != 200:
                        self._log_bbb_result(
                            'get',
                            OUTCOME_FAILURE,
                            status=resp.status,
                            duration_ms=duration_ms,
                            error_code='http_error',
                        )
                        logger.error('Could not contact BBB. Return code: %s', resp.status)
                        return False

                    body = await resp.read()

                root = etree.fromstring(body)
                if root.xpath("returncode")[0].text != "SUCCESS":
                    self._log_bbb_result(
                        'get',
                        OUTCOME_FAILURE,
                        status=200,
                        duration_ms=duration_ms,
                        error_code='bbb_error',
                    )
                    logger.error('Could not contact BBB. API returncode was not SUCCESS.')
                    return False
        except Exception:
            self._log_bbb_result(
                'get',
                OUTCOME_FAILURE,
                duration_ms=int((time.monotonic() - started) * 1000),
                error_code='request_error',
            )
            logger.exception("Could not contact BBB.")
            return False
        self._log_bbb_result('get', OUTCOME_SUCCESS, status=200, duration_ms=duration_ms)
        return root

    async def _post(self, url, xmldata, disable_ssl=False):
        started = time.monotonic()
        duration_ms = 0
        try:
            ssl_opt = False if disable_ssl else None
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    URL(url, encoded=True),
                    data=xmldata,
                    headers={"Content-Type": "application/xml"},
                    ssl=ssl_opt,
                ) as resp:
                    duration_ms = int((time.monotonic() - started) * 1000)
                    if resp.status != 200:
                        self._log_bbb_result(
                            'post',
                            OUTCOME_FAILURE,
                            status=resp.status,
                            duration_ms=duration_ms,
                            error_code='http_error',
                        )
                        logger.error('Could not contact BBB. Return code: %s', resp.status)
                        return False

                    body = await resp.read()

                root = etree.fromstring(body)
                if root.xpath("returncode")[0].text != "SUCCESS":
                    self._log_bbb_result(
                        'post',
                        OUTCOME_FAILURE,
                        status=200,
                        duration_ms=duration_ms,
                        error_code='bbb_error',
                    )
                    logger.error('Could not contact BBB. API returncode was not SUCCESS.')
                    return False
        except Exception:
            self._log_bbb_result(
                'post',
                OUTCOME_FAILURE,
                duration_ms=int((time.monotonic() - started) * 1000),
                error_code='request_error',
            )
            logger.exception("Could not contact BBB.")
            return False
        self._log_bbb_result('post', OUTCOME_SUCCESS, status=200, duration_ms=duration_ms)
        return root

    async def get_join_url_for_room(self, room, user, moderator=False):
        m = [m for m in room.module_config if m["type"] == "call.bigbluebutton"][0]
        config = m["config"]
        create_params, server = await get_create_params_for_room(
            room,
            record=config.get("record", False),
            voice_bridge=config.get("voice_bridge", None),
            prefer_server=config.get("prefer_server", None),
            guest_policy=(
                "ASK_MODERATOR"
                if config.get("waiting_room", False)
                else "ALWAYS_ACCEPT"
            ),
        )
        create_url = get_url("create", create_params, server.url, server.secret)

        presentation = config.get("presentation", None)
        disable_ssl = getattr(server, "disable_ssl", False)
        if presentation and presentation.strip():
            xml = get_presentation_xml(presentation)
            req = await self._post(create_url, xml, disable_ssl=disable_ssl)
        else:
            req = await self._get(create_url, disable_ssl=disable_ssl)

        if req is False:
            return

        show_publicly = bool(getattr(user, "show_publicly", True)) if user else True
        effective_profile = public_profile(
            getattr(user, "profile", None) or {},
            show_publicly=show_publicly,
        )
        avatar = {}
        if isinstance(effective_profile, dict):
            avatar_url = (effective_profile.get("avatar") or {}).get("url")
            if avatar_url:
                avatar = {"avatarURL": avatar_url}

        scheme = (
            "http://" if settings.DEBUG else "https://"
        )  # TODO: better determinator?
        domain = self.event.domain or settings.SITE_NETLOC
        display_name = (
            (effective_profile.get("display_name") if isinstance(effective_profile, dict) else None)
            or (getattr(user, "fullname", None) if show_publicly else None)
            or (user.email.split("@")[0] if show_publicly and getattr(user, "email", None) else None)
            or "Attendee"
        )
        user_id = str(user.pk) if user else "anonymous"
        join_params = {
            "meetingID": create_params["meetingID"],
            "fullName": escape_name(display_name),
            "userID": user_id,
                "password": (
                    create_params["moderatorPW"]
                    if moderator
                    else create_params["attendeePW"]
                ),
                "joinViaHtml5": "true",
                **avatar,
                "guest": (
                    "true"
                    if not moderator and config.get("waiting_room", False)
                    else "false"
                ),
                "userdata-bbb_show_public_chat_on_login": "false",
                # "userdata-bbb_mirror_own_webcam": "true",  unfortunately mirrors for everyone, which breaks things
                "userdata-bbb_skip_check_audio": "true",
                "userdata-bbb_listen_only_mode": (
                    "false" if config.get("auto_microphone", False) else "true"
                ),
                "userdata-bbb_auto_share_webcam": (
                    "true" if config.get("auto_camera", False) else "false"
                ),
                "userdata-bbb_skip_video_preview": (
                    "true" if config.get("auto_camera", False) else "false"
                ),
                "userdata-bbb_hide_presentation_on_join": (
                    "true" if config.get("hide_presentation", False) else "false"
                ),
            }

        is_local_domain = any(h in domain for h in ("localhost", "127.0.0.1", ".local", ".test"))
        if not is_local_domain:
            join_params["userdata-bbb_custom_style_url"] = (
                scheme + domain + reverse("live:css.bbb")
            )

        return get_url(
            "join",
            join_params,
            server.url,
            server.secret,
        )

    async def get_join_url_for_call_id(self, call_id, user):
        create_params, server = await get_create_params_for_call_id(
            call_id, False, user
        )
        if not create_params:
            return
        create_url = get_url("create", create_params, server.url, server.secret)
        if await self._get(create_url, disable_ssl=getattr(server, "disable_ssl", False)) is False:
            return

        effective_profile = public_profile(
            getattr(user, "profile", None) or {},
            show_publicly=bool(getattr(user, "show_publicly", True)),
        )
        if isinstance(effective_profile, dict) and (effective_profile.get("avatar") or {}).get("url"):
            avatar = {"avatarURL": effective_profile["avatar"]["url"]}
        else:
            avatar = {}

        scheme = (
            "http://" if settings.DEBUG else "https://"
        )  # TODO: better determinator?
        domain = self.event.domain or settings.SITE_NETLOC
        return get_url(
            "join",
            {
                "meetingID": create_params["meetingID"],
                "fullName": escape_name(effective_profile.get("display_name", "") if isinstance(effective_profile, dict) else ""),
                **avatar,
                "userID": str(user.pk),
                "password": create_params["moderatorPW"],
                "joinViaHtml5": "true",
                "userdata-bbb_custom_style_url": scheme
                + domain
                + reverse("live:css.bbb"),
                "userdata-bbb_show_public_chat_on_login": "false",
                # "userdata-bbb_mirror_own_webcam": "true",  unfortunately mirrors for everyone, which breaks things
                "userdata-bbb_auto_share_webcam": "true",
                "userdata-bbb_skip_check_audio": "true",
                "userdata-bbb_listen_only_mode": "false",  # in a group call, listen-only does not make sense
                "userdata-bbb_auto_swap_layout": "true",  # in a group call, you'd usually not have a presentation
            },
            server.url,
            server.secret,
        )

    @database_sync_to_async
    def _get_possible_servers(self):
        return list(
            BBBServer.objects.filter(
                Q(event_exclusive=self.event) | Q(event_exclusive__isnull=True),
                active=True,
            )
        )

    async def get_recordings_for_room(self, room):
        recordings = []
        call = await get_call_for_room(room)
        if not call:
            return recordings

        successful_request = False
        servers = await self._get_possible_servers()
        recording_urls = [
            get_url(
                "getRecordings",
                {"meetingID": call.meeting_id, "state": "any"},
                server.url,
                server.secret,
            )
            for server in servers
        ]
        responses = await asyncio.gather(
            *(
                self._get(
                    url,
                    timeout=10,
                    disable_ssl=getattr(server, "disable_ssl", False),
                )
                for url, server in zip(recording_urls, servers)
            )
        )
        for server, recordings_url, root in zip(servers, recording_urls, responses):
            try:
                if root is False:
                    continue

                server_recordings = []
                tz = ZoneInfo(self.event.timezone)
                recordings_nodes = root.xpath("recordings")
                if not recordings_nodes:
                    logger.error("BBB recordings response from server %s has no recordings container", server)
                    continue
                for rec in recordings_nodes[0].xpath("recording"):
                    url_presentation = url_screenshare = url_video = url_notes = None
                    for f in rec.xpath("playback/format"):
                        if f.xpath("type")[0].text == "presentation":
                            url_presentation = f.xpath("url")[0].text
                        if f.xpath("type")[0].text == "screenshare":
                            url_screenshare = f.xpath("url")[0].text
                        if f.xpath("type")[0].text == "video":
                            url_video = f.xpath("url")[0].text
                        if f.xpath("type")[0].text == "notes":
                            url_notes = f.xpath("url")[0].text
                        if f.xpath("type")[0].text == "Video":
                            url_video = f.xpath("url")[0].text
                            # Work around an upstream bug
                            if "///" in url_video:
                                url_video = url_video.replace(
                                    "///",
                                    f"//{urlparse(recordings_url).hostname}/",
                                )
                        if (
                            not url_presentation
                            and not url_screenshare
                            and not url_video
                            and not url_notes
                        ):
                            continue
                    server_recordings.append(
                        {
                            "start": (
                                # BBB outputs timestamps in server time, not UTC :( Let's assume the BBB server time
                                # is the same as ours…
                                datetime.fromtimestamp(
                                    int(rec.xpath("startTime")[0].text) / 1000,
                                    ZoneInfo(settings.TIME_ZONE),
                                )
                            )
                            .astimezone(tz)
                            .isoformat(),
                            "end": (
                                datetime.fromtimestamp(
                                    int(rec.xpath("endTime")[0].text) / 1000,
                                    ZoneInfo(settings.TIME_ZONE),
                                )
                            )
                            .astimezone(tz)
                            .isoformat(),
                            "participants": rec.xpath("participants")[0].text,
                            "state": rec.xpath("state")[0].text,
                            "url": url_presentation,
                            "url_video": url_video,
                            "url_screenshare": url_screenshare,
                            "url_notes": url_notes,
                        }
                    )
                recordings.extend(server_recordings)
                successful_request = True
            except Exception:
                log_event(
                    'video',
                    'connection.get',
                    OUTCOME_FAILURE,
                    error_code='parse_error',
                    backend='bbb',
                    event_id=getattr(self.event, 'pk', None),
                )
                logger.exception('Could not fetch recordings from BBB server')
        if successful_request:
            log_event(
                'video',
                'recording.fetch',
                OUTCOME_SUCCESS,
                event_id=getattr(self.event, 'pk', None),
                object_id=getattr(room, 'pk', None),
                backend='bbb',
            )
        return recordings if successful_request else None
