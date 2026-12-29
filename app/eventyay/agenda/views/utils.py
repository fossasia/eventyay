import copy
import hashlib
import json
import logging
import random
import string
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.models import AnonymousUser
from django.core import signing
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.db.models import Case, Count, F, IntegerField, OrderBy, Q, Value, When
from django.db.models.functions import Coalesce, NullIf
from django.http import HttpRequest, HttpResponse, HttpResponseNotModified, HttpResponseRedirect
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.encoding import force_str
from django.utils.html import strip_tags
from django.utils.translation import activate, get_language
from django.utils.translation import gettext_lazy as _
from django_context_decorator import context
from django_scopes import scope
from i18nfield.utils import I18nJSONEncoder

from eventyay.base.models import SpeakerProfile, SubmissionStates, TalkSlot, User
from eventyay.base.models.submission import SubmissionFavourite
from eventyay.base.operational_logging import OUTCOME_FAILURE, log_event
from eventyay.base.services.stale_cache import (
    bump_schedule_cache_version_on_commit,
    get_schedule_cache_version,
)
from eventyay.common.exporter import BaseExporter
from eventyay.common.signals import register_data_exporters, register_my_data_exporters
from eventyay.common.social_links import serialize_social_link
from eventyay.common.text.path import safe_filename
from eventyay.common.views.helpers import build_login_url_with_next
from eventyay.person.services import build_public_speaker_role
from eventyay.person.tasks import enqueue_missing_photo_thumbnails
from eventyay.schedule.exporters import FavedICalExporter, filter_featured_public_talk_slots
from eventyay.talk_rules.agenda import (
    accepted_sessions_publicly_visible,
    can_list_released_schedule_speakers,
    can_open_speakers_page,
    can_view_private_testmode_schedule,
    can_view_private_testmode_speaker_names,
    can_view_public_schedule_sessions,
    can_view_schedule,
    early_public_speaker_profiles,
    has_public_featured_speakers,
    is_early_speakers_page_open,
    is_submission_visible_via_accepted,
    is_submission_visible_via_featured,
    pending_public_submission_codes_for_speaker,
    public_speaker_profile_order,
    public_speakers_list_available,
    require_wip_schedule_access,
    schedule_exposes_slot_times,
    speaker_may_show_pending_sessions,
    submission_belongs_to_early_public_speaker,
    submission_belongs_to_public_featured_speaker,
)
from eventyay.talk_rules.submission import (
    are_featured_exports_available,
    are_featured_speakers_visible,
    are_featured_submissions_visible,
    can_use_featured_exports,
    featured_submissions_for_event,
    include_public_featured_speaker_metadata,
    schedule_widget_featured_cache_key_part,
)


# Same escaping Django applies inside json_script to prevent XSS in <script> tags.
JSON_SCRIPT_ESCAPES = {ord('>'): '\\u003E', ord('<'): '\\u003C', ord('&'): '\\u0026'}

CACHE_TTL = 600
# Public pages can hit the unreleased schedule before the first release.
# The version in the key drops the entry when schedule data changes.
PUBLIC_WIP_SCHEDULE_CACHE_TTL = 60
FEATURED_SESSIONS_PAGE_SIZE = 48
FEATURED_SESSIONS_SORTS = ('title', 'title_desc', 'popularity')

EMPTY_LANDING_FEATURED_WIDGET = {'speakers': [], 'talks': [], 'tracks': [], 'rooms': []}
SPEAKERS_LIST_JSON_QUERY_KEYS = ('page', 'q', 'sort', 'track', 'language', 'featured')
SPEAKERS_LIST_MULTI_QUERY_KEYS = frozenset({'track', 'language'})

MAX_CALENDAR_REDIRECT_URL_LENGTH = 3000


def public_schedule_cache_variant(event) -> str:
    """Shared versioned key fragment for public landing and speakers caches."""
    schedule = event.current_schedule
    schedule_pk = schedule.pk if schedule else 0
    version = get_schedule_cache_version(event.pk)
    settings_part = schedule_widget_featured_cache_key_part(event)
    language = get_language() or ''
    return (
        f'{event.pk}:v{version}:{schedule_pk}:'
        f'tp={int(bool(event.talks_published))}:'
        f'pt={int(bool(event.private_testmode_talks_enabled))}:'
        f'{settings_part}:{language}'
    )


def landing_featured_widget_cache_key(event) -> str:
    return f'eagenda:landing-featured:{public_schedule_cache_variant(event)}'


def _query_digest(parts) -> str:
    raw = json.dumps(parts, separators=(',', ':')) if parts else 'default'
    return hashlib.md5(raw.encode(), usedforsecurity=False).hexdigest()


def request_query_digest(request: HttpRequest, keys, multi_keys=frozenset()) -> str:
    """Stable cache fragment for a fixed set of GET keys.

    Scalar keys keep the last value. Multi-value keys are sorted so order does not matter.
    Page 1 is omitted so it shares a key with a request that has no page parameter.
    """
    parts = []
    for key in keys:
        if key in multi_keys:
            values = sorted(str(value) for value in request.GET.getlist(key) if value)
        else:
            value = request.GET.get(key)
            values = [str(value)] if value else []
        if key == 'page':
            values = [value for value in values if value != '1']
        if values:
            parts.append((key, values))
    return _query_digest(parts)


def speakers_list_query_digest(request: HttpRequest) -> str:
    return request_query_digest(request, SPEAKERS_LIST_JSON_QUERY_KEYS, SPEAKERS_LIST_MULTI_QUERY_KEYS)


def speakers_list_json_cache_key(request: HttpRequest) -> str:
    return f'eagenda:speakers:v2:{public_schedule_cache_variant(request.event)}:{speakers_list_query_digest(request)}'


def speakers_list_meta_cache_key(event) -> str:
    return f'eagenda:speakers-meta:{public_schedule_cache_variant(event)}'


def speakers_json_page_url(request: HttpRequest, page: int | None) -> str | None:
    if not page:
        return None
    query_dict = request.GET.copy()
    query_dict['page'] = page
    return request.build_absolute_uri(f'{request.path}?{query_dict.urlencode()}')


def speakers_json_next_url(request: HttpRequest, next_page: int | None) -> str | None:
    return speakers_json_page_url(request, next_page)


def get_cached_payload(cache_key: str) -> dict | None:
    cached = cache.get(cache_key)
    if cached is None:
        return None
    return copy.deepcopy(cached)


def store_cached_payload(cache_key: str, payload: dict) -> None:
    cache.set(cache_key, copy.deepcopy(payload), CACHE_TTL)


def get_cached_speakers_list_json_payload(request: HttpRequest) -> dict | None:
    if request.event.private_testmode_talks_enabled:
        return None
    return get_cached_payload(speakers_list_json_cache_key(request))


def store_speakers_list_json_payload(request: HttpRequest, payload: dict) -> None:
    if request.event.private_testmode_talks_enabled:
        return
    store_cached_payload(speakers_list_json_cache_key(request), payload)


def build_google_calendar_url(title, dates, location, details) -> str:
    base_url = 'https://calendar.google.com/calendar/render'
    params = {
        'action': 'TEMPLATE',
        'text': str(title or ''),
        'dates': dates,
        'location': str(location or ''),
    }
    plain_details = strip_tags(str(details or ''))
    if not plain_details:
        return f'{base_url}?{urlencode(params)}'
    params['details'] = plain_details
    while len(f'{base_url}?{urlencode(params)}') > MAX_CALENDAR_REDIRECT_URL_LENGTH and params['details']:
        params['details'] = params['details'][:-16]
    if not params['details']:
        del params['details']
    return f'{base_url}?{urlencode(params)}'


def escape_json_for_script(json_str: str) -> str:
    """Escape a JSON string for safe embedding in an HTML ``<script>`` tag."""
    return json_str.translate(JSON_SCRIPT_ESCAPES)


def speaker_public_field_flags(event):
    """Return (include_avatar, include_biography) for public speaker pages."""
    try:
        cfp = event.cfp
    except ObjectDoesNotExist:
        return False, False
    include_avatar = cfp.request_avatar and cfp.public_avatar
    include_biography = getattr(cfp, 'public_biography', False)
    return include_avatar, include_biography


def speaker_public_social_links_enabled(event) -> bool:
    """Whether public speaker cards may include social links."""
    try:
        cfp = event.cfp
    except ObjectDoesNotExist:
        return False
    return bool(getattr(cfp, 'request_social_links', False) and cfp.is_field_public('social_links'))


def speaker_public_photo_attribution_flags(event) -> tuple[bool, bool]:
    """Return visibility flags for public speaker photo attribution."""
    try:
        cfp = event.cfp
    except ObjectDoesNotExist:
        return False, False
    if not (cfp.request_avatar and cfp.public_avatar):
        return False, False
    return (
        bool(cfp.request_avatar_source and cfp.is_field_public('avatar_source')),
        bool(cfp.request_avatar_license and cfp.is_field_public('avatar_license')),
    )


def speaker_public_content_locale_enabled(event) -> bool:
    """Whether public speaker cards may include session content locales."""
    try:
        return bool(event.cfp.public_content_locale)
    except ObjectDoesNotExist:
        return False


def normalize_locale_code(code: str | None) -> str:
    if not code:
        return ''
    return str(code).strip().lower().replace('_', '-')


def matching_content_locales(selected: Sequence[str], available: Iterable[str]) -> list[str]:
    """Expand language filters so ``en`` also matches ``en-us`` (and vice versa)."""
    selected_norm = {normalize_locale_code(code) for code in selected if code}
    selected_primary = {code.split('-', 1)[0] for code in selected_norm if code}
    matches: list[str] = []
    seen: set[str] = set()
    for code in list(selected) + list(available):
        if not code or code in seen:
            continue
        normalized = normalize_locale_code(code)
        primary = normalized.split('-', 1)[0]
        if normalized in selected_norm or primary in selected_primary:
            matches.append(code)
            seen.add(code)
    return matches


# --- Featured speaker widget payloads (pre-agenda public access) ---


def speaker_profile_display_order():
    """Order speaker profiles by orga position, then named speakers before unnamed."""
    name = Coalesce(NullIf(F('display_name'), Value('')), F('user__fullname'))
    return (
        OrderBy(F('position'), nulls_last=True),
        Case(
            When(Q(display_name__isnull=True) | Q(display_name=''), user__fullname='', then=Value(1)),
            When(Q(display_name__isnull=True) | Q(display_name=''), user__fullname__isnull=True, then=Value(1)),
            default=Value(0),
            output_field=IntegerField(),
        ),
        OrderBy(name),
        'pk',
    )


def _speaker_session_payload(talk, *, show_content_locale=True) -> dict:
    submission = talk.submission
    start = talk.local_start or talk.start
    end = talk.local_end or talk.end
    track = submission.track if submission else None
    room = talk.room
    content_locale = ''
    if show_content_locale and submission:
        content_locale = submission.content_locale or ''
    return {
        'id': submission.code if submission else None,
        'slot_id': talk.pk,
        'title': submission.title if submission else talk.description,
        'start': start.isoformat() if start else None,
        'end': end.isoformat() if end else None,
        'track': {
            'id': str(track.id),
            'name': track.name,
            'color': track.color,
        } if track else None,
        'room': {
            'id': str(room.id),
            'name': room.name,
        } if room else None,
        'content_locale': content_locale,
    }


def _sort_speaker_sessions(sessions: list[dict]) -> list[dict]:
    return sorted(
        sessions,
        key=lambda session: (
            session.get('start') is None,
            session.get('start') or '',
            session.get('slot_id') or 0,
        ),
    )


def _early_speaker_sessions(event, user_ids, *, show_content_locale: bool) -> dict[int, list[dict]]:
    """Confirmed sessions per speaker, without date or room, for the early speakers page."""
    submissions = (
        event.submissions.filter(state=SubmissionStates.CONFIRMED, speakers__in=user_ids)
        .select_related('track')
        .prefetch_related('speakers')
        .order_by('title', 'pk')
        .distinct()
    )
    sessions: dict[int, list[dict]] = {}
    for submission in submissions:
        track = submission.track
        session = {
            'id': submission.code,
            'slot_id': None,
            'title': submission.title,
            'start': None,
            'end': None,
            'track': {'id': str(track.id), 'name': track.name, 'color': track.color} if track else None,
            'room': None,
            'content_locale': (submission.content_locale or '') if show_content_locale else '',
        }
        for speaker in submission.speakers.all():
            sessions.setdefault(speaker.id, []).append(session)
    return sessions


def build_speaker_cards(profiles, event):
    """Build paginated speaker cards for the public speakers overview.

    Cards keep the fields the Vue speakers UI used from full schedule JSON
    (biography when public, social links, avatar thumbnails, session times,
    room, track, and locale) without embedding the entire schedule.
    """
    include_avatar, include_biography = speaker_public_field_flags(event)
    show_social_links = speaker_public_social_links_enabled(event)
    include_avatar_source, include_avatar_license = speaker_public_photo_attribution_flags(event)
    show_content_locale = speaker_public_content_locale_enabled(event)
    early = is_early_speakers_page_open(event)
    include_featured = early or include_public_featured_speaker_metadata(AnonymousUser(), event)
    cards = []
    profile_list = list(profiles)

    schedule = event.current_schedule
    talks = []
    user_ids = [profile.user_id for profile in profile_list]
    if schedule and not early:
        talks = list(
            schedule.talks.select_related(
                'room', 'submission__track', 'submission__event', 'submission__submission_type'
            )
            .only(
                'schedule_id',  # The reverse manager uses this to attach the schedule to each slot.
                'start',
                'end',
                'room__name',
                'submission__code',
                'submission__title',
                'submission__content_locale',
                'submission__track__name',
                'submission__track__color',
                'submission__event__timezone',
                'submission__duration',
                'submission__submission_type__default_duration',
            )
            .prefetch_related('submission__speakers')
            .filter(
                room__isnull=False,
                room__deleted=False,
                room__is_unscheduled=False,
                start__isnull=False,
                is_visible=True,
                submission__isnull=False,
                submission__speakers__in=user_ids,
            )
            .exclude(submission__state=SubmissionStates.DELETED)
            .distinct()
        )

    speaker_sessions_map: dict[int, list[dict]] = {}
    if early:
        speaker_sessions_map = _early_speaker_sessions(event, user_ids, show_content_locale=show_content_locale)
    for talk in talks:
        if not talk.submission:
            continue
        session = _speaker_session_payload(talk, show_content_locale=show_content_locale)
        for speaker in talk.submission.speakers.all():
            speaker_sessions_map.setdefault(speaker.id, []).append(session)

    missing_thumb_profile_ids = []
    for profile in profile_list:
        user = profile.user
        is_featured = bool(profile.is_featured) if include_featured else False
        card = {
            'code': user.code,
            'name': profile.public_name,
            'biography': (profile.biography or '') if include_biography else '',
            'speaker_role': build_public_speaker_role(profile, event),
            'is_featured': is_featured,
            'featured_position': profile.position if is_featured else None,
            'avatar': None,
            'avatar_thumbnail_default': None,
            'avatar_thumbnail_tiny': None,
            'sessions': _sort_speaker_sessions(speaker_sessions_map.get(user.id, [])),
        }
        if profile.has_photo and include_avatar_source and profile.photo_source:
            card['avatar_source'] = profile.photo_source
        if profile.has_photo and include_avatar_license and profile.photo_license:
            card['avatar_license'] = profile.photo_license
        if include_avatar:
            avatar = profile.list_photo_urls()
            card.update(avatar)
            if profile.needs_photo_thumbnails(avatar):
                missing_thumb_profile_ids.append(profile.pk)
        if show_social_links:
            card['social_links'] = [serialize_social_link(link) for link in profile.social_links.all()]
        cards.append(card)

    enqueue_missing_photo_thumbnails(event.pk, missing_thumb_profile_ids)
    return cards


def get_public_featured_speaker_profiles(event, *, limit=None):
    """Return featured speaker profiles in public display order."""
    qs = (
        SpeakerProfile.objects.filter(event=event, is_featured=True, removed_at__isnull=True)
        .select_related('user', 'event')
        .prefetch_related('social_links')
        .order_by(*speaker_profile_display_order())
    )
    if limit is not None:
        qs = qs[:limit]
    return list(qs)


def get_featured_speaker_profile_by_code(event, speaker_code):
    return (
        SpeakerProfile.objects.filter(
            event=event,
            user__code__iexact=speaker_code,
            is_featured=True,
            removed_at__isnull=True,
        )
        .select_related('user', 'event')
        .first()
    )


def get_speaker_profile_by_code(event, speaker_code):
    return (
        SpeakerProfile.objects.filter(event=event, user__code__iexact=speaker_code)
        .select_related('user', 'event', 'event__organizer')
        .order_by(*public_speaker_profile_order())
        .first()
    )


def load_public_featured_speaker_profiles(user, event, *, limit=None):
    if not are_featured_speakers_visible(user, event):
        return []
    with scope(event=event):
        return get_public_featured_speaker_profiles(event, limit=limit)


def public_featured_speaker_profiles_queryset(event):
    return SpeakerProfile.objects.filter(event=event, is_featured=True, removed_at__isnull=True).select_related(
        'user',
        'event',
        'event__organizer',
    )


def speaker_dict_from_profile(
    event,
    profile,
    *,
    include_avatar=None,
    include_biography=None,
    include_featured_metadata=True,
):
    """Serialize a speaker profile for schedule-shaped widget payloads."""
    if not profile or not profile.user_id:
        return None
    if include_avatar is None or include_biography is None:
        avatar_flag, biography_flag = speaker_public_field_flags(event)
        if include_avatar is None:
            include_avatar = avatar_flag
        if include_biography is None:
            include_biography = biography_flag
    user = profile.user
    is_featured = bool(profile.is_featured) if include_featured_metadata else False

    speaker_data = {
        'code': user.code,
        'name': profile.public_name,
        'biography': (profile.biography or '') if include_biography else '',
        'speaker_role': build_public_speaker_role(profile, event),
        'is_featured': is_featured,
        'featured_position': profile.position if is_featured else None,
    }
    speaker_data.update(profile.list_photo_urls(include=include_avatar))
    include_avatar_source, include_avatar_license = speaker_public_photo_attribution_flags(event)
    if include_avatar_source and profile.has_photo and profile.photo_source:
        speaker_data['avatar_source'] = profile.photo_source
    if include_avatar_license and profile.has_photo and profile.photo_license:
        speaker_data['avatar_license'] = profile.photo_license
    if speaker_public_social_links_enabled(event):
        speaker_data['social_links'] = [
            serialize_social_link(link) for link in profile.social_links.all()
        ]
    return speaker_data


def _empty_widget_schedule_meta(event, *, speakers_list_public=False):
    return {
        'tracks': [],
        'rooms': [],
        'version': '',
        'timezone': event.timezone,
        'event_start': event.date_from.isoformat(),
        'event_end': event.date_to.isoformat(),
        'content_locales': event.content_locales if speaker_public_content_locale_enabled(event) else [],
        'speakers_list_public': speakers_list_public,
        'feature_flags': event.schedule_client_feature_flags(),
    }


def build_unavailable_widget_schedule_data(event):
    """Schedule-shaped payload for embeds when no released schedule exists yet."""
    return {
        **_empty_widget_schedule_meta(event),
        'talks': [],
        'speakers': [],
        'schedule_unavailable': True,
    }


def starred_sharing_payload(user, event):
    public_url = None
    if user.show_publicly and user.code and not user.deleted:
        public_url = f'{event.urls.base}people/{user.code}/stars/'
    return {'show_publicly': bool(user.show_publicly), 'public_url': public_url}


def hide_private_speaker_names(data):
    hidden_fields = {
        'name',
        'biography',
        'avatar',
        'avatar_thumbnail_default',
        'avatar_thumbnail_tiny',
        'avatar_source',
        'avatar_license',
        'social_links',
    }
    result = dict(data)
    result['speakers'] = [
        {key: value for key, value in speaker.items() if key not in hidden_fields}
        if isinstance(speaker, dict)
        else speaker
        for speaker in data.get('speakers', [])
    ]
    return result


def redact_private_speaker_names(data, *, event, user, request=None):
    if (
        event.private_testmode_talks_enabled
        and can_view_private_testmode_schedule(user, event, request=request)
        and not can_view_private_testmode_speaker_names(user, event, request=request)
    ):
        return hide_private_speaker_names(data)
    return data


def serialize_widget_schedule_data(data, *, event=None, user=None, request=None):
    if event is not None and isinstance(data, dict):
        from django.contrib.auth.models import AnonymousUser

        data = dict(data)
        data = redact_private_speaker_names(data, event=event, user=user, request=request)
        data['exports_disabled'] = (
            not are_featured_exports_available(event)
            or bool(data.get('exports_disabled'))
        )
        if 'speakers_list_public' not in data:
            data['speakers_list_public'] = can_list_released_schedule_speakers(AnonymousUser(), event)
    return escape_json_for_script(json.dumps(data, cls=I18nJSONEncoder))


def featured_schedule_talk_slots(schedule):
    """Featured talk slots that match public schedule visibility rules."""
    if not schedule:
        return TalkSlot.objects.none()
    return filter_featured_public_talk_slots(schedule.talks.filter(is_visible=True))


def event_has_public_featured_schedule_talks(event):
    """Whether the event has featured sessions displayable on the public schedule."""
    if not event.current_schedule:
        return False
    return featured_schedule_talk_slots(event.current_schedule).exists()


def build_featured_only_schedule_data_from_profiles(event, profiles, *, speakers_list_public=False):
    speakers = []
    for profile in profiles:
        speaker_data = speaker_dict_from_profile(event, profile)
        if speaker_data:
            speakers.append(speaker_data)
    if not speakers:
        return None
    return {
        'talks': [],
        'speakers': speakers,
        **_empty_widget_schedule_meta(event, speakers_list_public=speakers_list_public),
    }


def build_featured_only_schedule_data(event, *, extra_speakers=None):
    """Build schedule-shaped data containing featured speakers and no talk slots."""
    data = build_featured_only_schedule_data_from_profiles(
        event,
        get_public_featured_speaker_profiles(event),
    )
    if not data:
        speakers = [speaker for speaker in (extra_speakers or []) if isinstance(speaker, dict)]
        if not speakers:
            return None
        return {'talks': [], 'speakers': speakers, **_empty_widget_schedule_meta(event, speakers_list_public=False)}
    if extra_speakers:
        seen_codes = {speaker.get('code') for speaker in data['speakers'] if speaker.get('code')}
        for speaker in extra_speakers:
            if isinstance(speaker, dict) and speaker.get('code') not in seen_codes:
                data['speakers'].append(speaker)
                seen_codes.add(speaker['code'])
    return data


def merge_featured_speakers_into_schedule_data(event, schedule_data, featured_profiles):
    schedule_speakers = list(schedule_data.get('speakers', []) or [])
    speakers_by_code = {
        speaker.get('code'): speaker
        for speaker in schedule_speakers
        if isinstance(speaker, dict) and speaker.get('code')
    }

    for profile in featured_profiles:
        if not profile.user_id:
            continue
        speaker_data = speaker_dict_from_profile(event, profile)
        if not speaker_data:
            continue
        code = profile.user.code
        existing = speakers_by_code.get(code)
        if existing:
            existing['is_featured'] = True
            existing['featured_position'] = profile.position
            if speaker_data.get('biography') and not existing.get('biography'):
                existing['biography'] = speaker_data['biography']
            for field in ('avatar', 'avatar_thumbnail_default', 'avatar_thumbnail_tiny'):
                if speaker_data.get(field) and not existing.get(field):
                    existing[field] = speaker_data[field]
            continue
        schedule_speakers.append(speaker_data)
        speakers_by_code[code] = speaker_data
    schedule_data['speakers'] = schedule_speakers
    return schedule_data


def filter_schedule_data_to_featured_speakers(schedule_data, featured_speaker_user_codes):
    featured_codes = {(code or '').lower() for code in featured_speaker_user_codes if code}
    filtered_talks = [
        talk
        for talk in schedule_data.get('talks', []) or []
        if featured_codes.intersection({(code or '').lower() for code in talk.get('speakers') or []})
    ]
    schedule_data['talks'] = filtered_talks
    track_ids = {talk.get('track') for talk in filtered_talks if talk.get('track') is not None}
    room_ids = {talk.get('room') for talk in filtered_talks if talk.get('room') is not None}
    schedule_data['tracks'] = [
        track for track in schedule_data.get('tracks', []) if track.get('id') in track_ids
    ]
    schedule_data['rooms'] = [
        room for room in schedule_data.get('rooms', []) if room.get('id') in room_ids
    ]
    schedule_data['speakers'] = [
        speaker
        for speaker in schedule_data.get('speakers', []) or []
        if isinstance(speaker, dict) and (speaker.get('code') or '').lower() in featured_codes
    ]
    return schedule_data


def _ordered_featured_speakers_from_profiles(event, featured_profiles, schedule_speakers_by_code=None):
    schedule_speakers_by_code = schedule_speakers_by_code or {}
    ordered_speakers = []
    for profile in featured_profiles:
        speaker_data = speaker_dict_from_profile(event, profile)
        if not speaker_data:
            continue
        schedule_speaker = schedule_speakers_by_code.get(speaker_data['code'])
        if schedule_speaker:
            speaker_data = {
                **schedule_speaker,
                **speaker_data,
                'is_featured': True,
                'featured_position': profile.position,
            }
        ordered_speakers.append(speaker_data)
    return ordered_speakers


def featured_speaker_talk_codes(schedule, featured_profiles) -> set[str]:
    """Visible talk codes for the given featured speaker profiles only."""
    user_ids = [profile.user_id for profile in featured_profiles if profile.user_id]
    if not schedule or not user_ids:
        return set()
    return set(
        schedule.talks.filter(
            is_visible=True,
            submission__speakers__in=user_ids,
        ).values_list('submission__code', flat=True)
    )


def build_landing_featured_speakers_widget_schedule(event, user, featured_profiles, request=None):
    """Build widget schedule payload for the event landing page featured speakers block."""
    featured_speaker_user_codes = {profile.user.code for profile in featured_profiles if profile.user_id}
    speakers_list_public = public_speakers_list_available(user, event, request=request)
    base_data = build_featured_only_schedule_data_from_profiles(
        event,
        featured_profiles,
        speakers_list_public=speakers_list_public,
    )
    if not base_data:
        return None

    schedule = event.current_schedule or getattr(event, 'wip_schedule', None)
    show_public_times = can_view_public_schedule_sessions(user, event, schedule, request=request)
    featured = include_public_featured_speaker_metadata(user, event)
    filtered = {'speakers': [], 'talks': [], 'tracks': [], 'rooms': []}

    if show_public_times and schedule:
        submission_codes = featured_speaker_talk_codes(schedule, featured_profiles)
        if submission_codes:
            with scope(event=event):
                schedule_data = schedule.build_data(
                    all_talks=not schedule.version,
                    include_featured_speaker_metadata=featured,
                    respect_public_visibility=True,
                    submission_codes=submission_codes,
                )
            schedule_data = merge_featured_speakers_into_schedule_data(event, schedule_data, featured_profiles)
            filtered = filter_schedule_data_to_featured_speakers(schedule_data, featured_speaker_user_codes)
            base_data['talks'] = filtered.get('talks', [])
            base_data['tracks'] = filtered.get('tracks', [])
            base_data['rooms'] = filtered.get('rooms', [])
            _append_missing_pending_submissions(
                base_data,
                event,
                user,
                featured_speaker_user_codes,
            )
        else:
            filtered = _apply_pending_speaker_talks(
                base_data,
                event,
                user,
                schedule,
                featured_speaker_user_codes,
                featured=featured,
            )
    else:
        filtered = _apply_pending_speaker_talks(
            base_data,
            event,
            user,
            schedule,
            featured_speaker_user_codes,
            featured=featured,
        )

    schedule_speakers_by_code = {
        speaker['code']: speaker
        for speaker in filtered.get('speakers', [])
        if isinstance(speaker, dict) and speaker.get('code')
    }
    base_data['speakers'] = _ordered_featured_speakers_from_profiles(
        event,
        featured_profiles,
        schedule_speakers_by_code,
    )
    base_data['speakers_list_public'] = speakers_list_public
    return base_data


def get_or_build_landing_featured_widget_schedule(event, user, request=None):
    """Return every public featured speaker for the landing widget, using versioned cache."""
    with scope(event=event):
        private_mode = event.private_testmode_talks_enabled
        cache_key = None if private_mode else landing_featured_widget_cache_key(event)
        if cache_key:
            cached = cache.get(cache_key)
            if cached is not None:
                if not cached.get('speakers'):
                    return None
                return copy.deepcopy(cached)

        profiles = load_public_featured_speaker_profiles(user, event)
        if not profiles:
            if cache_key:
                cache.set(cache_key, copy.deepcopy(EMPTY_LANDING_FEATURED_WIDGET), CACHE_TTL)
            return None

        schedule_data = build_landing_featured_speakers_widget_schedule(event, user, profiles, request=request)
        if not schedule_data:
            schedule_data = build_featured_only_schedule_data_from_profiles(
                event,
                profiles,
                speakers_list_public=public_speakers_list_available(AnonymousUser(), event),
            )
        if schedule_data and private_mode:
            schedule_data = redact_private_speaker_names(
                schedule_data,
                event=event,
                user=user,
                request=request,
            )
        if cache_key:
            cache.set(cache_key, copy.deepcopy(schedule_data or EMPTY_LANDING_FEATURED_WIDGET), CACHE_TTL)
        return schedule_data


def get_or_build_speakers_list_meta(event) -> dict:
    """Return speakers-overview metadata, using versioned cache."""
    private_mode = event.private_testmode_talks_enabled
    cache_key = None if private_mode else speakers_list_meta_cache_key(event)
    if cache_key:
        cached = cache.get(cache_key)
        if cached is not None:
            return copy.deepcopy(cached)

    with scope(event=event):
        schedule = event.current_schedule
        early = is_early_speakers_page_open(event)
        listed_profiles = (
            early_public_speaker_profiles(event)
            if early
            else SpeakerProfile.objects.filter(event=event, user__in=event.speakers)
        )
        meta = {
            'tracks': [],
            'content_locales': [],
            'timezone': event.timezone,
            'feature_flags': event.schedule_client_feature_flags(),
            'has_featured_speakers': listed_profiles.filter(is_featured=True).exists(),
        }
        if early:
            # The early list sorts featured speakers first whatever "Show featured speakers" says.
            meta['feature_flags']['featured_speakers_enabled'] = True
        elif schedule:
            meta['tracks'] = [
                {'id': str(track.pk), 'name': track.name, 'color': track.color}
                for track in event.tracks.filter(
                    submissions__slots__schedule=schedule,
                    submissions__slots__is_visible=True,
                ).distinct()
            ]
            if speaker_public_content_locale_enabled(event):
                locales = (
                    schedule.talks.filter(is_visible=True)
                    .exclude(submission__content_locale__isnull=True)
                    .exclude(submission__content_locale='')
                    .values_list('submission__content_locale', flat=True)
                    .distinct()
                )
                meta['content_locales'] = sorted(set(locales))
    if cache_key:
        cache.set(cache_key, copy.deepcopy(meta), CACHE_TTL)
    return meta


def build_pending_speaker_schedule_json(event, user, speaker_code, featured, request=None):
    """Build speaker-scoped schedule JSON with coming-soon sessions before public release."""
    profile = get_speaker_profile_by_code(event, speaker_code)
    if not profile:
        return '{}'
    data = build_featured_only_schedule_data_from_profiles(event, [profile])
    if not data:
        return '{}'

    schedule = event.current_schedule or getattr(event, 'wip_schedule', None)
    _apply_pending_speaker_talks(data, event, user, schedule, {speaker_code}, featured=featured)
    data['exports_disabled'] = True
    return serialize_widget_schedule_data(data, event=event, user=user, request=request)


def _serialize_schedule_build_data(schedule, **build_kwargs) -> str:
    user = build_kwargs.pop('user', None)
    request = build_kwargs.pop('request', None)
    data = schedule.build_data(**build_kwargs)
    return serialize_widget_schedule_data(data, event=schedule.event, user=user, request=request)


def build_schedule_meta_json(event, schedule) -> str:
    """Build escaped JSON for the pretalx-schedule-meta inline script tag."""
    version = schedule.version if schedule else None
    released = list(
        event.schedules.filter(version__isnull=False)
        .order_by('-published')
        .values_list('version', flat=True)
    )
    base_schedule_url = str(event.urls.schedule)
    current_version = event.current_schedule.version if event.current_schedule else None
    versions = [
        {'version': v, 'url': f'{base_schedule_url}v/{v}/', 'isCurrent': v == current_version} for v in released
    ]
    meta = {
        'version': version or '',
        'is_current': schedule == event.current_schedule if schedule else False,
        'changelog_url': str(event.urls.changelog),
        'current_schedule_url': base_schedule_url if event.current_schedule else '',
        'versions': versions,
        'exporters': build_public_schedule_exporters(event, version=version),
    }
    return escape_json_for_script(json.dumps(meta))


def _featured_exporter_url(url: str) -> str:
    separator = '&' if '?' in url else '?'
    return f'{url}{separator}featured=true'


def build_featured_schedule_meta_json(event, schedule) -> str:
    version = schedule.version if schedule else None
    featured_exporters = []
    if are_featured_exports_available(event):
        featured_exporters = [
            {**exporter, 'export_url': _featured_exporter_url(exporter['export_url'])}
            for exporter in build_public_schedule_exporters(event, version=version)
        ]
    meta = {
        'version': version or '',
        'is_current': schedule == event.current_schedule if schedule else False,
        'changelog_url': '',
        'current_schedule_url': '',
        'versions': [],
        'exporters': featured_exporters,
    }
    return escape_json_for_script(json.dumps(meta))


def build_enriched_schedule_json(request: HttpRequest, *, wip_preview: bool = False) -> str:
    """Serialize schedule data for inline first-party agenda views.

    Public talk/speaker pages embed the released schedule. WIP preview pages
    (``schedule/v/wip/...``) embed the editable WIP schedule without public
    visibility filters.

    The result is cached for 5 minutes (keyed on schedule PK so invalidation is
    automatic when a new version is published).  WIP schedules are never cached.
    """
    event = request.event
    if wip_preview:
        require_wip_schedule_access(request)
        schedule = event.wip_schedule
    else:
        with scope(event=event):
            if event.private_testmode_talks_enabled and not can_view_private_testmode_schedule(
                request.user,
                event,
                request=request,
            ):
                return '{}'
            schedule = event.current_schedule
    if not schedule:
        return '{}'

    featured = include_public_featured_speaker_metadata(request.user, event)
    cache_key = None
    if schedule.version and not event.private_testmode_talks_enabled:
        cache_version = get_schedule_cache_version(event.pk)
        cache_key = enriched_schedule_cache_key(
            event.pk,
            schedule.pk,
            featured,
            cache_version=cache_version,
        )
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

    result = _serialize_schedule_build_data(
        schedule,
        all_talks=wip_preview or not schedule.version,
        enrich=True,
        include_featured_speaker_metadata=featured,
        respect_public_visibility=not wip_preview,
        user=request.user,
        request=request,
    )

    if cache_key is not None:
        cache.set(cache_key, result, CACHE_TTL)
    return result


def build_public_starred_schedule_json(request: HttpRequest, starred_codes: Iterable[str]) -> str:
    """Schedule JSON for a public starred-sessions page.

    Visitors who can open the schedule receive slot times, rooms, and tracks.
    Everyone else receives only the starred talks, without unpublished schedule metadata.
    """
    payload = build_enriched_schedule_json(request)
    if can_view_schedule(request.user, request.event):
        return payload
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return '{}'
    if not isinstance(data, dict):
        return '{}'

    allowed = {code for code in starred_codes if code}
    talks = []
    for talk in data.get('talks') or []:
        if not isinstance(talk, dict):
            continue
        code = talk.get('code')
        if code not in allowed:
            continue
        _mark_talk_schedule_pending(talk)
        talk['track'] = None
        talk.pop('exporters', None)
        talks.append(talk)
    speaker_codes = {code for talk in talks for code in (talk.get('speakers') or []) if code}
    data['talks'] = talks
    data['speakers'] = [
        speaker
        for speaker in data.get('speakers') or []
        if isinstance(speaker, dict) and speaker.get('code') in speaker_codes
    ]
    data['rooms'] = []
    data['tracks'] = []
    return serialize_widget_schedule_data(
        data,
        event=request.event,
        user=request.user,
        request=request,
    )


def build_schedule_json(
    request: HttpRequest,
    schedule=None,
    *,
    compact: bool = True,
    include_text: bool = False,
    on_date=None,
    view_timezone: str | None = None,
    include_scheduled_slots: bool | None = None,
    respect_public_visibility: bool = True,
) -> str:
    """Build schedule JSON for inline embedding on schedule pages.

    The interactive schedule embeds one compact day (no abstracts, descriptions,
    biographies, exporter URLs, or full-size avatars). List view asks for session
    text because those pages render abstracts. Released schedules are cached for
    5 minutes keyed on schedule PK. The public unreleased schedule is cached
    briefly and keyed on the schedule cache version. Organiser previews are not.
    """
    if schedule is None:
        with scope(event=request.event):
            schedule = request.event.current_schedule
    if not schedule:
        return '{}'
    if request.event.private_testmode_talks_enabled and not can_view_private_testmode_schedule(
        request.user,
        request.event,
        request=request,
    ):
        return '{}'

    featured = include_public_featured_speaker_metadata(request.user, request.event)
    settings_part = schedule_widget_featured_cache_key_part(request.event)
    if include_scheduled_slots is None:
        include_scheduled_slots = schedule_exposes_slot_times(
            request.user,
            request.event,
            schedule,
            request=request,
        )
    language = get_language() or ''
    cache_public_wip = respect_public_visibility and not schedule.version
    private_mode = request.event.private_testmode_talks_enabled
    if not private_mode and (schedule.version or cache_public_wip):
        version_part = f':ver={get_schedule_cache_version(schedule.event_id)}'
        cache_key = (
            f'eagenda:schedule:{schedule.pk}:{int(featured)}:{settings_part}:'
            f'compact={int(compact)}:text={int(include_text)}:'
            f'slots={int(include_scheduled_slots)}:'
            f'pub={int(respect_public_visibility)}:'
            f'date={on_date or ""}:tz={view_timezone or ""}:{language}'
            f'{version_part}'
        )
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

    build_kwargs = {
        # An unreleased schedule has no version. Organiser previews still need
        # every grid entry. Public responses use the public slot filter so
        # unpublished breaks and other private placements stay off the page.
        'all_talks': not bool(schedule.version) and not respect_public_visibility,
        'enrich': False,
        'include_featured_speaker_metadata': featured,
        'include_scheduled_slots': include_scheduled_slots,
        'respect_public_visibility': respect_public_visibility,
    }
    if compact:
        build_kwargs.update(
            compact=True,
            include_text=include_text,
            on_date=on_date,
            view_timezone=view_timezone,
        )
    result = _serialize_schedule_build_data(
        schedule,
        user=request.user,
        request=request,
        **build_kwargs,
    )

    if not private_mode and schedule.version:
        cache.set(cache_key, result, CACHE_TTL)
    elif not private_mode and cache_public_wip:
        cache.set(cache_key, result, PUBLIC_WIP_SCHEDULE_CACHE_TTL)
    return result


def _featured_sessions_sort(request):
    sort = (request.GET.get('sort') or 'title').strip()
    if sort not in FEATURED_SESSIONS_SORTS:
        return 'title'
    return sort


def _featured_submission_queryset(event, *, sort, query):
    """Featured submissions in list order, without loading every row."""
    submissions = featured_submissions_for_event(event)
    if query:
        submissions = submissions.filter(Q(title__icontains=query) | Q(abstract__icontains=query))
    if sort == 'popularity':
        return submissions.annotate(_fav_count=Count('favourites')).order_by('-_fav_count', 'title', 'code')
    if sort == 'title_desc':
        return submissions.order_by('-title', 'code')
    return submissions.order_by('title', 'code')


def _featured_sessions_page(event, *, sort, query, page):
    codes = _featured_submission_queryset(event, sort=sort, query=query).values_list('code', flat=True)
    paginator = Paginator(codes, FEATURED_SESSIONS_PAGE_SIZE)
    if paginator.count == 0:
        return [], 0, 1, 1
    try:
        page_obj = paginator.page(page)
    except (EmptyPage, PageNotAnInteger):
        page_obj = paginator.page(paginator.num_pages)
    return list(page_obj.object_list), paginator.count, page_obj.number, paginator.num_pages


def _limit_featured_page_collections(data):
    """Keep only rooms, tracks, and speakers used by this page of talks."""
    talks = data.get('talks') or []
    room_ids = {talk.get('room') for talk in talks if talk.get('room') is not None}
    track_ids = {talk.get('track') for talk in talks if talk.get('track') is not None}
    speaker_codes = {code for talk in talks for code in (talk.get('speakers') or []) if code}
    data['rooms'] = [room for room in data.get('rooms') or [] if room.get('id') in room_ids]
    data['tracks'] = [track for track in data.get('tracks') or [] if track.get('id') in track_ids]
    data['speakers'] = [
        speaker for speaker in data.get('speakers') or [] if speaker.get('code') in speaker_codes
    ]
    return data


def _featured_sessions_cache_key(event, *, page, sort, query, public_times):
    parts = []
    if page != 1:
        parts.append(('page', [str(page)]))
    if query:
        parts.append(('q', [query]))
    parts.append(('sort', [sort]))
    return (
        f'eagenda:featured-sessions:{public_schedule_cache_variant(event)}:'
        f'pub={int(bool(public_times))}:{_query_digest(parts)}'
    )


def build_featured_schedule_payload(request: HttpRequest) -> dict:
    """One page of featured sessions, plus the counts the list pager needs."""
    event = request.event
    sort = _featured_sessions_sort(request)
    query = (request.GET.get('q') or '').strip()[:200]
    try:
        requested_page = int(request.GET.get('page') or 1)
    except (TypeError, ValueError):
        requested_page = 1

    published = event.current_schedule
    public_times = can_view_public_schedule_sessions(
        request.user,
        event,
        published,
        request=request,
    )
    page_codes, total, page, num_pages = _featured_sessions_page(
        event,
        sort=sort,
        query=query,
        page=requested_page,
    )
    private_mode = event.private_testmode_talks_enabled
    cache_key = None
    if not private_mode:
        cache_key = _featured_sessions_cache_key(
            event,
            page=page,
            sort=sort,
            query=query,
            public_times=public_times,
        )
        cached = get_cached_payload(cache_key)
        if cached is not None:
            return cached
    featured = are_featured_submissions_visible(request.user, event)
    featured_by_code = {}
    if page_codes:
        featured_by_code = {
            submission.code: submission
            for submission in featured_submissions_for_event(event).filter(code__in=page_codes)
        }

    if not total:
        data = _empty_featured_schedule_data(event)
        data['talks'] = []
        data['rooms'] = []
    elif published:
        data = published.build_data(
            all_talks=False,
            enrich=False,
            submission_codes=set(page_codes),
            include_featured_speaker_metadata=featured,
        )
        if not public_times:
            _withhold_unpublished_schedule_details(data, event)
    else:
        wip = event.wip_schedule
        if wip and page_codes:
            data = wip.build_data(
                all_talks=True,
                enrich=False,
                submission_codes=set(page_codes),
                include_featured_speaker_metadata=featured,
                respect_public_visibility=False,
            )
            _withhold_unpublished_schedule_details(data, event)
        else:
            data = _empty_featured_schedule_data(event)

    _append_missing_featured_submissions(data, featured_by_code, event)
    order = {code: index for index, code in enumerate(page_codes)}
    data['talks'] = sorted(
        data.get('talks') or [],
        key=lambda talk: order.get(talk.get('code'), len(order)),
    )
    _ensure_schedule_speakers(data, event, featured)
    if public_times:
        _limit_featured_page_collections(data)
    else:
        data['rooms'] = []
    data['exports_disabled'] = not are_featured_exports_available(event)
    data['count'] = total
    data['page'] = page
    data['num_pages'] = num_pages
    data['page_size'] = FEATURED_SESSIONS_PAGE_SIZE
    if private_mode:
        data = redact_private_speaker_names(
            data,
            event=event,
            user=request.user,
            request=request,
        )
    if cache_key:
        store_cached_payload(cache_key, data)
    return data


def build_featured_schedule_json(request: HttpRequest) -> str:
    """Build schedule JSON for the featured page, including unscheduled featured sessions."""
    if not featured_submissions_for_event(request.event).exists():
        return '{}'
    return escape_json_for_script(json.dumps(build_featured_schedule_payload(request), cls=I18nJSONEncoder))


def _pending_submission_codes_for_speakers(event, user, speaker_user_codes):
    pending_codes = set()
    for speaker_code in speaker_user_codes:
        pending_codes.update(pending_public_submission_codes_for_speaker(event, user, speaker_code))
    return pending_codes


def _load_pending_speaker_talks(event, user, schedule, speaker_user_codes, *, featured):
    pending_codes = _pending_submission_codes_for_speakers(event, user, speaker_user_codes)
    if not schedule or not pending_codes:
        return {'talks': [], 'tracks': [], 'rooms': [], 'speakers': []}
    with scope(event=event):
        schedule_data = schedule.build_data(
            all_talks=False,
            submission_codes=pending_codes,
            include_featured_speaker_metadata=featured,
            respect_public_visibility=False,
        )
    filtered = filter_schedule_data_to_featured_speakers(schedule_data, speaker_user_codes)
    _withhold_unpublished_schedule_details(filtered, event)
    return filtered


def _append_missing_pending_submissions(data, event, user, speaker_user_codes):
    """Add coming-soon talk entries for pending sessions missing from schedule data."""
    if not speaker_user_codes:
        return
    present_codes = {talk.get('code') for talk in data.get('talks', []) if talk.get('code')}
    missing_codes = _pending_submission_codes_for_speakers(event, user, speaker_user_codes) - present_codes
    if not missing_codes:
        return

    with scope(event=event):
        submissions = (
            event.submissions.filter(code__in=missing_codes)
            .select_related('submission_type', 'event', 'event__organizer')
            .prefetch_related('speakers')
            .order_by('title')
        )
    for submission in submissions:
        data['talks'].append(_pending_featured_talk_data(submission, event))


def _apply_pending_speaker_talks(data, event, user, schedule, speaker_user_codes, *, featured):
    filtered = _load_pending_speaker_talks(event, user, schedule, speaker_user_codes, featured=featured)
    data['talks'] = filtered.get('talks', [])
    data['tracks'] = filtered.get('tracks', [])
    data['rooms'] = filtered.get('rooms', [])
    _append_missing_pending_submissions(data, event, user, speaker_user_codes)
    return filtered


def _append_missing_featured_submissions(data, featured_by_code, event):
    present_codes = {talk.get('code') for talk in data.get('talks', [])}
    for code, submission in sorted(featured_by_code.items(), key=lambda item: str(item[1].title)):
        if code not in present_codes:
            data['talks'].append(_pending_featured_talk_data(submission, event))


def _empty_featured_schedule_data(event):
    schedule = event.wip_schedule
    data = schedule.build_data(
        all_talks=True,
        enrich=False,
        submission_codes=set(),
        include_featured_speaker_metadata=True,
        respect_public_visibility=False,
    )
    data['talks'] = []
    if not speaker_public_content_locale_enabled(event):
        data['content_locales'] = []
    return data


def _pending_featured_talk_data(submission, event):
    cfp = event.cfp
    show_abstract = cfp.public_abstract
    show_do_not_record = cfp.request_do_not_record
    show_content_locale = cfp.public_content_locale
    talk_speakers = list(submission.speakers.all())
    return {
        'code': submission.code,
        'id': submission.code,
        'title': submission.title,
        'abstract': submission.abstract if show_abstract else '',
        'description': '',
        'speakers': [speaker.code for speaker in talk_speakers],
        'track': submission.track_id,
        'start': None,
        'end': None,
        'room': None,
        'duration': submission.get_duration(),
        'updated': submission.updated.isoformat() if submission.updated else None,
        'state': None,
        'fav_count': 0,
        'do_not_record': submission.do_not_record if show_do_not_record else None,
        'tags': submission.get_tag(),
        'session_type': submission.submission_type.name,
        'content_locale': submission.content_locale if show_content_locale else '',
        'schedule_pending': True,
    }


def _mark_talk_schedule_pending(talk_data):
    talk_data['start'] = None
    talk_data['end'] = None
    talk_data['room'] = None
    talk_data['stream_url'] = None
    talk_data['stream_type'] = None
    talk_data['schedule_pending'] = True
    return talk_data


def _withhold_unpublished_schedule_details(data, event):
    """Remove room, stream, and non-public language metadata from a coming-soon payload."""
    show_content_locale = speaker_public_content_locale_enabled(event)
    for talk in data.get('talks', []):
        _mark_talk_schedule_pending(talk)
        if not show_content_locale:
            talk['content_locale'] = ''
    if not show_content_locale:
        data['content_locales'] = []
    data['rooms'] = []
    return data


def _ensure_schedule_speakers(data, event, include_featured_speaker_metadata):
    existing = {speaker['code'] for speaker in data.get('speakers', [])}
    needed_codes = {
        code
        for talk in data.get('talks', [])
        for code in talk.get('speakers') or []
        if code not in existing
    }
    if not needed_codes:
        return

    users = User.objects.filter(code__in=needed_codes)
    profiles = {}
    for profile in (
        SpeakerProfile.objects.filter(event=event, user__in=users)
        .select_related('user', 'event')
        .order_by(*public_speaker_profile_order())
    ):
        profiles.setdefault(profile.user_id, profile)
    include_avatar, include_biography = speaker_public_field_flags(event)
    missing_thumb_profile_ids = []

    for user in users:
        profile = profiles.get(user.pk)
        speaker_data = {
            'code': user.code,
            'name': profile.public_name if profile else user.fullname or None,
            'biography': getattr(profile, 'biography', '') if include_biography else '',
            'is_featured': bool(getattr(profile, 'is_featured', False)),
            'featured_position': getattr(profile, 'position', None),
        }
        if profile:
            speaker_data.update(profile.list_photo_urls(include=include_avatar))
            if include_avatar and profile.needs_photo_thumbnails(speaker_data):
                missing_thumb_profile_ids.append(profile.pk)
        else:
            speaker_data.update(
                {'avatar': None, 'avatar_thumbnail_default': None, 'avatar_thumbnail_tiny': None}
            )
        if not include_featured_speaker_metadata:
            speaker_data['is_featured'] = False
            speaker_data['featured_position'] = None
        data.setdefault('speakers', []).append(speaker_data)
    enqueue_missing_photo_thumbnails(event.pk, missing_thumb_profile_ids)


def _schedule_json_includes_talk(schedule_json: str, submission_code: str) -> bool:
    try:
        data = json.loads(schedule_json)
    except json.JSONDecodeError:
        return False
    code = (submission_code or '').lower()
    if not code:
        return False
    for talk in data.get('talks', []) or []:
        if isinstance(talk, dict) and (talk.get('code') or '').lower() == code:
            return True
    return False


def build_pre_agenda_featured_talk_schedule_json(event, user, submission_code, request=None):
    """Build talk detail JSON for featured sessions before a schedule is released."""
    submission = (
        event.submissions.filter(code__iexact=submission_code)
        .select_related('submission_type')
        .prefetch_related('speakers')
        .first()
    )
    if not submission or not (
        is_submission_visible_via_featured(user, submission)
        or submission_belongs_to_public_featured_speaker(user, submission)
        or submission_belongs_to_early_public_speaker(submission)
        or is_submission_visible_via_accepted(user, submission)
    ):
        return '{}'

    featured = include_public_featured_speaker_metadata(user, event)
    data = _empty_featured_schedule_data(event)
    data['rooms'] = []
    talk = _pending_featured_talk_data(submission, event)
    if event.cfp.public_description:
        talk['description'] = submission.description
    data['talks'] = [talk]
    _ensure_schedule_speakers(data, event, featured)
    return serialize_widget_schedule_data(data, event=event, user=user, request=request)


def enriched_schedule_cache_key(
    event_id: int,
    schedule_pk: int,
    featured: bool,
    *,
    cache_version: int | None = None,
) -> str:
    if cache_version is None:
        cache_version = get_schedule_cache_version(event_id)
    return f'eagenda:enriched:{schedule_pk}:{int(featured)}:ver={cache_version}'


def talk_detail_cache_key(
    event_id: int,
    schedule_pk: int,
    submission_code: str,
    featured: bool,
    *,
    cache_version: int | None = None,
) -> str:
    if cache_version is None:
        cache_version = get_schedule_cache_version(event_id)
    return f'eagenda:talk:{schedule_pk}:{submission_code}:{int(featured)}:ver={cache_version}'


def speaker_detail_cache_key(
    event_id: int,
    schedule_pk: int,
    speaker_code: str,
    featured: bool,
    *,
    cache_version: int | None = None,
) -> str:
    if cache_version is None:
        cache_version = get_schedule_cache_version(event_id)
    return f'eagenda:speaker:v2:{schedule_pk}:{speaker_code}:{int(featured)}:ver={cache_version}'


def build_talk_schedule_json(request: HttpRequest, submission_code: str) -> str:
    """Build a minimal non-enriched schedule JSON scoped to a single talk.

    Only the target talk's slot is included.  Resources, answers, and exporters
    are intentionally omitted here; the Vue ``TalkDetail`` component fetches them
    from the submissions API endpoint so the inlined HTML payload stays tiny.
    """
    event = request.event
    user = request.user
    with scope(event=event):
        schedule = event.current_schedule
    featured = include_public_featured_speaker_metadata(user, event)

    if not can_view_public_schedule_sessions(user, event, schedule, request=request):
        return build_pre_agenda_featured_talk_schedule_json(event, user, submission_code, request=request)

    if schedule.version and not event.private_testmode_talks_enabled:
        cache_version = get_schedule_cache_version(event.pk)
        cache_key = talk_detail_cache_key(
            event.pk,
            schedule.pk,
            submission_code,
            featured,
            cache_version=cache_version,
        )
        cached = cache.get(cache_key)
        if cached is not None and _schedule_json_includes_talk(cached, submission_code):
            return cached

    result = _serialize_schedule_build_data(
        schedule,
        enrich=False,
        submission_codes={submission_code},
        include_featured_speaker_metadata=featured,
        user=user,
        request=request,
    )

    if not _schedule_json_includes_talk(result, submission_code):
        featured_result = build_pre_agenda_featured_talk_schedule_json(
            event,
            user,
            submission_code,
            request=request,
        )
        if featured_result != '{}':
            result = featured_result

    if (
        schedule.version
        and not event.private_testmode_talks_enabled
        and _schedule_json_includes_talk(result, submission_code)
    ):
        cache.set(cache_key, result, CACHE_TTL)
    return result


def build_speaker_schedule_json_for_schedule(event, schedule, speaker_code, featured, user=None, request=None):
    """Build speaker-scoped schedule JSON without reading/writing the cache."""
    talk_codes = set(
        schedule.talks.filter(
            submission__speakers__code__iexact=speaker_code,
            is_visible=True,
        ).values_list('submission__code', flat=True)
    )

    data = schedule.build_data(
        enrich=False,
        submission_codes=talk_codes,
        include_featured_speaker_metadata=featured,
    )

    if not any(s['code'].lower() == speaker_code.lower() for s in data.get('speakers', [])):
        profile = get_speaker_profile_by_code(event, speaker_code)
        if profile:
            speaker_data = speaker_dict_from_profile(
                event,
                profile,
                include_featured_metadata=featured,
            )
            if speaker_data:
                data.setdefault('speakers', []).append(speaker_data)

    # A confirmed session can appear on the speaker card before it has a public
    # slot. Keep that session on the profile as well.
    _append_missing_pending_submissions(data, event, AnonymousUser(), {speaker_code})

    if not talk_codes:
        data['exports_disabled'] = True

    return serialize_widget_schedule_data(data, event=event, user=user, request=request)


def build_speaker_schedule_json(request: HttpRequest, speaker_code: str) -> str:
    """Build a minimal non-enriched schedule JSON scoped to a single speaker.

    Only the speaker's visible talk slots are included.  Speaker biography and
    avatar are present without enrichment so the ``SpeakerDetail`` Vue component
    can render immediately from inline data without a separate widget fetch.
    Speaker calendar export URLs are computed client-side by ``speakerExportOptions``
    in ``SessionModal.vue``, so ``enrich=False`` is safe here.
    """
    event = request.event
    featured = include_public_featured_speaker_metadata(request.user, event)
    with scope(event=event):
        schedule = event.current_schedule
    if schedule and can_view_public_schedule_sessions(request.user, event, schedule, request=request):
        if schedule.version and not event.private_testmode_talks_enabled:
            cache_version = get_schedule_cache_version(event.pk)
            cache_key = speaker_detail_cache_key(
                event.pk,
                schedule.pk,
                speaker_code,
                featured,
                cache_version=cache_version,
            )
            cached = cache.get(cache_key)
            if cached is not None:
                return cached

        result = build_speaker_schedule_json_for_schedule(
            event,
            schedule,
            speaker_code,
            featured,
            user=request.user,
            request=request,
        )

        if schedule.version and not event.private_testmode_talks_enabled:
            cache.set(cache_key, result, CACHE_TTL)
        return result

    if not speaker_may_show_pending_sessions(request.user, event, speaker_code):
        return '{}'
    return build_pending_speaker_schedule_json(
        event,
        request.user,
        speaker_code,
        featured,
        request=request,
    )


def build_speakers_list_schedule_json(request: HttpRequest) -> str:
    """Build inline schedule JSON for the public speakers overview."""
    event = request.event
    user = request.user
    if not can_list_released_schedule_speakers(user, event, request=request):
        return ''
    schedule = event.current_schedule
    featured = include_public_featured_speaker_metadata(user, event)
    with scope(event=event):
        data = schedule.build_data(
            all_talks=not schedule.version,
            include_featured_speaker_metadata=featured,
        )
    if not data:
        return ''
    return serialize_widget_schedule_data(data, event=event, user=user, request=request)


def warm_scoped_schedule_caches(schedule, *, featured):
    """Pre-warm per-talk and per-speaker inline JSON caches for a released schedule."""
    if not schedule.version:
        return

    submission_codes = schedule.talks.filter(
        is_visible=True,
        submission__isnull=False,
    ).values_list('submission__code', flat=True).distinct()
    for submission_code in submission_codes:
        cache_version = get_schedule_cache_version(schedule.event_id)
        cache_key = talk_detail_cache_key(
            schedule.event_id,
            schedule.pk,
            submission_code,
            featured,
            cache_version=cache_version,
        )
        if cache.get(cache_key) is not None:
            continue
        cache.set(
            cache_key,
            _serialize_schedule_build_data(
                schedule,
                enrich=False,
                submission_codes={submission_code},
                include_featured_speaker_metadata=featured,
            ),
            CACHE_TTL,
        )

    speaker_codes = schedule.talks.filter(
        is_visible=True,
        submission__isnull=False,
    ).values_list('submission__speakers__code', flat=True).distinct()
    for speaker_code in speaker_codes:
        if not speaker_code:
            continue
        cache_version = get_schedule_cache_version(schedule.event_id)
        cache_key = speaker_detail_cache_key(
            schedule.event_id,
            schedule.pk,
            speaker_code,
            featured,
            cache_version=cache_version,
        )
        if cache.get(cache_key) is not None:
            continue
        cache.set(
            cache_key,
            build_speaker_schedule_json_for_schedule(schedule.event, schedule, speaker_code, featured),
            CACHE_TTL,
        )


def is_email_like(value: str) -> bool:
    value = (value or '').strip()
    if '@' not in value:
        return False
    local_part, _, domain = value.partition('@')
    if not local_part or not domain:
        return False
    return True


logger = logging.getLogger(__name__)


def load_starred_ics_token(token: str, *, event=None):
    """Validate and decode a starred-ICS token.

    Returns a tuple of (user_id, expiry_datetime_utc) on success, otherwise (None, None).
    Validation is centralized here so export + redirect flows share identical semantics.

    Note: Token lifetime is defined at issuance time (see ScheduleMixin.generate_ics_token):
    typically valid until event end + 24h, with a short-lived fallback after that point.
    Expiry is enforced via the embedded signed 'exp' timestamp.
    The token is also bound to the issuing event via a signed event identifier.
    """

    try:
        value = signing.loads(
            token,
            salt='my-starred-ics',
        )
        if event is not None:
            token_event_id = value.get('event_id')
            if not token_event_id or int(token_event_id) != event.pk:
                return None, None
        user_id = value['user_id']
        exp_ts = int(value['exp'])
        expiry_dt = datetime.fromtimestamp(exp_ts, tz=UTC)
        if expiry_dt <= timezone.now():
            return None, None
        return user_id, expiry_dt
    except (
        signing.BadSignature,
        KeyError,
        TypeError,
        ValueError,
        OSError,
        OverflowError,
    ) as e:
        logger.debug('Failed to parse ICS token: %s', e)
        return None, None


def parse_ics_token(token: str, *, event=None):
    user_id, _expiry_dt = load_starred_ics_token(token, event=event)
    return user_id


def redirect_to_presale_with_warning(request, message):
    """Redirect to the event presale area with a warning message."""
    messages.warning(request, message)
    return HttpResponseRedirect(request.event.urls.base)


def redirect_when_public_speakers_unavailable(request):
    """Send visitors back to the info page with the same messaging as the schedule page."""
    return redirect_to_presale_with_warning(request, _('No published schedule.'))


def is_public_schedule_empty(request):
    """True if a schedule is public but contains no published sessions."""
    return bool(
        request.event.is_public
        and request.event.get_feature_flag('show_schedule')
        and request.event.current_schedule
        and not request.event.has_schedule_content
    )


def is_public_speakers_list_empty(request):
    """True when the public speakers overview page has nothing to show."""
    with scope(event=request.event):
        if can_open_speakers_page(request.user, request.event, request=request):
            return not public_speakers_list_available(request.user, request.event, request=request)
        if has_public_featured_speakers(request.user, request.event):
            return False
        return bool(
            request.event.is_public
            and request.event.get_feature_flag('show_schedule')
            and request.event.current_schedule
            and not request.event.speakers.exists()
        )


def is_public_speakers_empty(request):
    """True if speakers are public but there are no published speakers."""
    with scope(event=request.event):
        if has_public_featured_speakers(request.user, request.event):
            return False
        if can_list_released_schedule_speakers(request.user, request.event, request=request):
            return False
        if accepted_sessions_publicly_visible(request.event):
            return False
        return bool(
            request.event.is_public
            and request.event.get_feature_flag('show_schedule')
            and request.event.current_schedule
            and not request.event.speakers.exists()
        )


def is_visible(exporter: BaseExporter, request: HttpRequest, public: bool = False) -> bool:
    if not public:
        return request.user.is_authenticated

    if not request.user.has_perm('base.list_schedule', request.event):
        if request.GET.get('featured') != 'true':
            return False
        return can_use_featured_exports(request.user, request.event)

    if isinstance(exporter, FavedICalExporter):
        return exporter.is_public(request=request)
    return bool(exporter.public)


def clear_featured_speakers_without_active_submissions(event, speakers):
    """Remove featured status from speakers who no longer have active submissions."""
    from eventyay.base.models import SpeakerProfile, Submission, SubmissionStates

    user_ids = [speaker.pk for speaker in speakers if speaker]
    if not user_ids:
        return

    inactive_states = SubmissionStates.terminal_states + (SubmissionStates.DRAFT,)
    active_speaker_ids = set(
        Submission.objects.filter(event=event, speakers__in=user_ids)
        .exclude(state__in=inactive_states)
        .values_list('speakers', flat=True)
        .distinct()
    )
    updated = SpeakerProfile.objects.filter(event=event, user_id__in=user_ids, is_featured=True).exclude(
        user_id__in=active_speaker_ids
    ).update(is_featured=False)
    if updated:
        bump_schedule_cache_version_on_commit(event.pk)


def clear_schedule_caches(event, submission=None, speaker=None):
    """Clear all eagenda schedule caches for the event's schedules."""
    with scope(event=event):
        schedule_pks = list(event.schedules.values_list('pk', flat=True))
        settings_part = schedule_widget_featured_cache_key_part(event)
        if speaker:
            speaker_codes = [speaker.code]
            submission_codes = list(
                event.submissions.filter(speakers=speaker).values_list('code', flat=True)
            )
        elif submission:
            speaker_codes = list(submission.speakers.values_list('code', flat=True))
            submission_codes = [submission.code]
        else:
            speaker_codes = []
            submission_codes = []

        cache_version = get_schedule_cache_version(event.pk)
        keys = []
        for schedule_pk in schedule_pks:
            for featured in (0, 1):
                keys.append(f'eagenda:schedule:{schedule_pk}:{featured}')
                keys.append(f'eagenda:schedule:{schedule_pk}:{featured}:{settings_part}')
                keys.append(f'eagenda:enriched:{schedule_pk}:{featured}')
                keys.append(f'eagenda:enriched:{schedule_pk}:{featured}:{settings_part}')
                keys.append(
                    enriched_schedule_cache_key(
                        event.pk,
                        schedule_pk,
                        bool(featured),
                        cache_version=cache_version,
                    )
                )
                for sub_code in submission_codes:
                    keys.append(f'eagenda:talk:{schedule_pk}:{sub_code}:{featured}')
                    keys.append(
                        talk_detail_cache_key(
                            event.pk,
                            schedule_pk,
                            sub_code,
                            bool(featured),
                            cache_version=cache_version,
                        )
                    )
                for code in speaker_codes:
                    keys.append(f'eagenda:speaker:{schedule_pk}:{code}:{featured}')
                    keys.append(f'eagenda:speaker:v2:{schedule_pk}:{code}:{featured}')
                    keys.append(
                        speaker_detail_cache_key(
                            event.pk,
                            schedule_pk,
                            code,
                            bool(featured),
                            cache_version=cache_version,
                        )
                    )

    cache.delete_many(keys)
    bump_schedule_cache_version_on_commit(event.pk)


def get_schedule_exporters(request, public=False):
    exporters = [exporter(request.event) for _, exporter in register_data_exporters.send_robust(request.event)]
    my_exporters = [exporter(request.event) for _, exporter in register_my_data_exporters.send_robust(request.event)]
    all_exporters = exporters + my_exporters
    return [
        exporter
        for exporter in all_exporters
        if (not isinstance(exporter, Exception) and is_visible(exporter, request, public=public))
    ]


def build_public_schedule_exporters(event, version=None, include_qrcode=True):
    """Build serialized exporter metadata for public schedule pages.

    Returns a list of dicts suitable for JSON serialization, each with
    identifier, verbose_name, icon, export_url, and qrcode_svg.
    Used by both the agenda view and the video SPA to ensure identical
    exporter lists in both UIs.  Result is cached for 5 minutes per
    (event.pk, version, active language) to avoid firing Django signals on every request.

    The video shell passes include_qrcode=False. QR drawings are about 10KB
    each and are only needed after the schedule export menu opens.
    """
    language = get_language() or ''
    cache_key = f'eagenda:exporters:{event.pk}:{version or ""}:{language}:{int(bool(include_qrcode))}'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    all_exporters = []
    for signal in (register_data_exporters, register_my_data_exporters):
        for _, exporter_cls in signal.send_robust(event):
            if isinstance(exporter_cls, Exception):
                continue
            exporter = exporter_cls(event)
            try:
                is_public = exporter.show_public
            except NotImplementedError:
                is_public = False
            if is_public:
                all_exporters.append(exporter)

    order = {
        'google-calendar': 0,
        'webcal': 1,
        'schedule.ics': 10,
        'schedule.json': 11,
        'schedule.xml': 12,
        'schedule.xcal': 13,
        'faved.ics': 14,
        'my-google-calendar': 100,
        'my-webcal': 101,
        'schedule-my.ics': 110,
        'schedule-my.json': 111,
        'schedule-my.xml': 112,
        'schedule-my.xcal': 113,
    }
    all_exporters.sort(key=lambda e: (order.get(e.identifier, 50), force_str(e.verbose_name), e.identifier))

    export_kwargs = {'organizer': event.organizer.slug, 'event': event.slug}
    view_name = 'agenda:export'
    if version:
        view_name = 'agenda:versioned-export'
        export_kwargs['version'] = version

    result = []
    for exporter in all_exporters:
        try:
            url = reverse(view_name, kwargs={**export_kwargs, 'name': exporter.identifier})
        except NoReverseMatch:
            continue
        result.append(
            {
                'identifier': exporter.identifier,
                'verbose_name': force_str(exporter.verbose_name),
                'icon': getattr(exporter, 'icon', ''),
                'export_url': url,
                'qrcode_svg': (
                    str(exporter.get_qrcode())
                    if include_qrcode and getattr(exporter, 'show_qrcode', False)
                    else ''
                ),
            }
        )
    cache.set(cache_key, result, CACHE_TTL)
    return result


def find_schedule_exporter(request, name, public=False):
    for exporter in get_schedule_exporters(request, public=public):
        if exporter.identifier == name:
            return exporter
    return None


def encode_email(email):
    """
    Encode email to a short hash and get first 7 characters
    @param email: User's email
    @return: encoded string
    """
    hash_object = hashlib.sha256(email.encode())
    hash_hex = hash_object.hexdigest()
    short_hash = hash_hex[:7]
    characters = string.ascii_letters + string.digits
    random_suffix = ''.join(random.choice(characters) for _ in range(7 - len(short_hash)))
    final_result = short_hash + random_suffix
    return final_result.upper()


def get_schedule_exporter_content(request, exporter_name, schedule, token=None):
    is_organizer = request.user.has_perm('base.orga_view_schedule', request.event)
    exporter = find_schedule_exporter(request, exporter_name, public=not is_organizer)
    if not exporter:
        return
    exporter.schedule = schedule
    exporter.is_orga = is_organizer
    exporter.featured_only = request.GET.get('featured') == 'true'
    lang_code = request.GET.get('lang')
    if lang_code and lang_code in request.event.locales:
        activate(lang_code)
    elif 'lang' in request.GET:
        activate(request.event.locale)
    if '-my' in exporter.identifier and request.user.id is None and not token:
        if request.GET.get('talks'):
            exporter.talk_ids = set(request.GET.get('talks').split(','))
        else:
            return HttpResponseRedirect(build_login_url_with_next(request.get_full_path()))
    if token and '-my' in exporter.identifier:
        user_id = parse_ics_token(token, event=request.event)
        if not user_id:
            return
        talk_ids = set(
            SubmissionFavourite.objects.filter(
                user_id=user_id,
                submission__event=request.event,
            ).values_list('submission__code', flat=True)
        )
        if talk_ids:
            exporter.talk_ids = talk_ids
    elif '-my' in exporter.identifier:
        talk_ids = set(
            SubmissionFavourite.objects.filter(
                user_id=request.user.id,
                submission__event=request.event,
            ).values_list('submission__code', flat=True)
        )
        if talk_ids:
            exporter.talk_ids = talk_ids
    try:
        file_name, file_type, data = exporter.render(request=request)
        etag = hashlib.sha1(str(data).encode()).hexdigest()
    except Exception:
        log_event('talk', 'export.error', OUTCOME_FAILURE, error_code='export_error', event_id=getattr(request.event, 'pk', None))
        logger.exception('Failed to render schedule exporter')
        return
    if request.headers.get('If-None-Match') == etag:
        return HttpResponseNotModified()
    headers = {'ETag': f'"{etag}"'}
    if file_type not in ('application/json', 'text/xml'):
        headers['Content-Disposition'] = f'attachment; filename="{safe_filename(file_name)}"'
    if exporter.cors:
        headers['Access-Control-Allow-Origin'] = exporter.cors
    return HttpResponse(data, content_type=file_type, headers=headers)


class WipAgendaPreviewPageMixin:
    """Shared setup for first-party HTML pages under ``schedule/v/wip/``."""

    wip_preview = True

    def dispatch(self, request, *args, **kwargs):
        require_wip_schedule_access(request)
        return super().dispatch(request, *args, **kwargs)

    @context
    def schedule_version(self):
        return 'wip'
