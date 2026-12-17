import logging
import re
import traceback
import zoneinfo
from contextlib import suppress
from urllib.parse import urljoin

import jwt
from django.conf import settings
from django.contrib.auth import login
from django.db.models import OuterRef, Subquery
from django.http import Http404
from django.shortcuts import redirect
from django.urls import resolve
from django.utils import timezone, translation
from django.utils.translation.trans_real import language_code_re, parse_accept_lang_header
from django_scopes import scope, scopes_disabled

from eventyay.base.models import Event, Organizer
from eventyay.base.models import User
from eventyay.base.models import Schedule
from eventyay.base.models.room import AnonymousInvite
from eventyay.common.utils.language import (
    get_event_enforce_ui_language,
    get_event_language_cookie_name,
    set_current_event_language,
    strict_match_language,
    validate_language,
)
from eventyay.common.views.helpers import build_login_url_with_next
from eventyay.talk_rules.agenda import agenda_page_allowed_without_talks_published, can_view_wip_schedule


logger = logging.getLogger(__name__)

# Anonymous room invite links are /<token>/, the same path as an organizer page.
ANONYMOUS_INVITE_TOKEN = re.compile(r'[a-km-np-zA-HJ-NP-Z1-9]{6}')


def _anonymous_invite_redirect(token):
    """Redirect an anonymous room invite link to the standalone anonymous view of its room."""
    try:
        invite = AnonymousInvite.objects.select_related('event__organizer').get(
            short_token=token,
            expires__gte=timezone.now(),
        )
    except AnonymousInvite.DoesNotExist:
        raise Http404('Invalid or expired anonymous room link')
    event = invite.event
    return redirect(f'/{event.organizer.slug}/{event.slug}/video/standalone/{invite.room_id}/anonymous#invite={token}')


def _request_is_wip_preview(url, request):
    if (url.kwargs or {}).get('version') == 'wip':
        return True
    if 'wip' in (url.url_name or ''):
        return True
    preview = request.GET.get('v') or request.GET.get('version')
    return preview == 'wip'


def _agenda_featured_allowed_without_talks_published(url, request, event):
    """Let featured/speaker pages load when org settings allow it, even if talks are not published yet."""
    if 'agenda' not in url.namespaces:
        return False

    user = getattr(request, 'user', None)
    if user is not None and _request_is_wip_preview(url, request) and can_view_wip_schedule(user, event):
        return True

    is_featured_export = (
        (url.url_name in ('export', 'export-tokenized') or url.url_name.startswith('export.'))
        and request.GET.get('featured') == 'true'
    )
    if is_featured_export:
        from eventyay.talk_rules.submission import can_use_featured_exports
        return can_use_featured_exports(request.user, event)

    if user is None:
        return False


    return agenda_page_allowed_without_talks_published(url.url_name, user, event, url_kwargs=url.kwargs)


def get_login_redirect(request):
    next_url = request.GET.get('next') or request.get_full_path()
    return redirect(build_login_url_with_next(next_url))


# Speaker self-service stays available after acceptance mail, before talk pages go live.
CFP_URLS_WITHOUT_TALKS_PUBLISHED = frozenset(
    {
        'event.logout',
        'event.auth',
        'event.reset',
        'event.recover',
        'event.new_recover',
        'event.login',
        'invitation.view',
        'event.user.view',
        'event.user.submissions',
        'event.user.mails',
        'event.user.submission.edit',
        'event.user.submission.withdraw',
        'event.user.submission.confirm',
        'event.user.submission.discard',
        'event.user.submission.invite',
        'event.user.submission.invite.resend',
        'event.user.submission.invite.revoke',
        'locale.set',
    }
)


class EventPermissionMiddleware:
    UNAUTHENTICATED_ORGA_URLS = (
        'invitation.view',
        'auth',
        'login',
        'auth.reset',
        'auth.recover',
        'event.auth.reset',
        'event.auth.recover',
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def _handle_orga_url(self, request, url):
        if request.uses_custom_domain:
            return redirect(urljoin(settings.SITE_URL, request.get_full_path()))
        if request.user.is_anonymous and url.url_name not in self.UNAUTHENTICATED_ORGA_URLS:
            return get_login_redirect(request)
        return None

    def _set_admin_mode_flag(self, request):
        user = getattr(request, 'user', None)
        if user is not None and getattr(user, 'is_authenticated', False):
            session_key = request.session.session_key if hasattr(request, 'session') else None
            user.admin_mode_active = user.has_active_staff_session(session_key)
        elif user is not None:
            user.admin_mode_active = False

    def __call__(self, request):
        self._set_admin_mode_flag(request)
        url = resolve(request.path_info)

        organizer_slug = url.kwargs.get('organizer')
        if organizer_slug:
            try:
                request.organizer = Organizer.objects.get(slug__iexact=organizer_slug)
            except Organizer.DoesNotExist:
                # Organizer pages win over invite links, so a link is only looked up when no
                # organizer has this short form. This needs the database, which URL resolution
                # must not use: under ASGI it runs inside the event loop.
                if url.view_name == 'presale:organizer.index' and ANONYMOUS_INVITE_TOKEN.fullmatch(organizer_slug):
                    return _anonymous_invite_redirect(organizer_slug)
                raise Http404('No Organizer matches the given query.')

        event_slug = url.kwargs.get('event')
        if event_slug:
            with scopes_disabled():
                try:
                    queryset = Event.objects.prefetch_related('extra_links', 'schedules').select_related(
                        'organizer', 'cfp'
                    )
                    latest_schedule_subquery = (
                        Schedule.objects.filter(event=OuterRef('pk'), published__isnull=False)
                        .order_by('-published')
                        .values('pk')[:1]
                    )
                    queryset = queryset.annotate(_current_schedule_pk=Subquery(latest_schedule_subquery))
                    
                    # If organizer is in URL, ensure event belongs to that organizer
                    if organizer_slug:
                        request.event = queryset.filter(
                            slug__iexact=event_slug,
                            organizer__slug__iexact=organizer_slug
                        ).first()
                        if not request.event:
                            with suppress(ValueError, TypeError):
                                event_id = int(event_slug)
                                request.event = queryset.filter(
                                    pk=event_id,
                                    organizer__slug__iexact=organizer_slug
                                ).first()
                    else:
                        request.event = queryset.filter(slug__iexact=event_slug).first()
                        if not request.event:
                            with suppress(ValueError, TypeError):
                                event_id = int(event_slug)
                                request.event = queryset.filter(pk=event_id).first()
                    if not request.event:
                        raise Http404("No Event matches the given query.")
                except ValueError:
                    raise Http404()
        event = getattr(request, 'event', None)

        self._select_locale(request)
        is_exempt = url.url_name == 'export' if 'agenda' in url.namespaces else request.path.startswith('/api/')

        if 'orga' in url.namespaces or ('plugins' in url.namespaces and request.path.startswith('/orga')):
            response = self._handle_orga_url(request, url)
            if response:
                return response
        elif event and request.event.custom_domain and not request.uses_custom_domain and not is_exempt:
            response = redirect(urljoin(request.event.custom_domain, request.get_full_path()))
            response['Access-Control-Allow-Origin'] = '*'
            return response
        if event and not event.user_can_view_talks(request.user, request=request):
            if 'agenda' in url.namespaces or 'cfp' in url.namespaces:
                speaker_cfp_page = (
                    'cfp' in url.namespaces and url.url_name in CFP_URLS_WITHOUT_TALKS_PUBLISHED
                )
                if url.url_name != 'event.css' and not speaker_cfp_page:
                    with scope(event=event):
                        if not _agenda_featured_allowed_without_talks_published(url, request, event):
                            raise Http404()
        if event:
            with scope(event=event):
                response = self.get_response(request)
        else:
            response = self.get_response(request)

        if is_exempt and not request.path.startswith('/api/') and 'Access-Control-Allow-Origin' not in response:
            response['Access-Control-Allow-Origin'] = '*'
        return response

    def _select_locale(self, request):
        # Clear previous event language for this thread
        set_current_event_language(None)
        request.event_language_enforce_ui = False

        # UI language: use full platform languages and keep existing precedence
        ui_supported = list(settings.LANGUAGES_INFORMATION)
        ui_language = (
            self._language_from_request(request, ui_supported)
            or self._language_from_user(request, ui_supported)
            or self._language_from_cookie(request, ui_supported)
            or self._language_from_browser(request, ui_supported)
            or settings.LANGUAGE_CODE
        )
        translation.activate(ui_language)
        request.LANGUAGE_CODE = translation.get_language()
        request.ui_language = ui_language

        # Event content language: limited to event locales when available
        event_language = None
        if hasattr(request, 'event') and request.event:
            event_supported = request.event.locales
            # Use the centralized helper so the default (ON) is declared in one place
            # and is consistent across the middleware and locale views.
            request.event_language_enforce_ui = get_event_enforce_ui_language(
                request.COOKIES,
                request.event.slug,
                request.event.organizer.slug,
            )

            ui_language_in_event_locales = bool(
                ui_language and strict_match_language(ui_language, event_supported)
            )

            if request.event_language_enforce_ui:
                strict_ui_language = strict_match_language(ui_language, event_supported)
                if strict_ui_language:
                    event_language = strict_ui_language

            cookie_name = get_event_language_cookie_name(request.event.slug, request.event.organizer.slug)
            if not event_language:
                # When the UI language is outside event locales, prefer the event's
                # default locale over a stale per-event language cookie.
                if ui_language_in_event_locales:
                    event_language = self._language_from_cookie(request, event_supported, cookie_name)
                if not event_language:
                    event_language = self._language_from_event(request, event_supported)
                if not event_language and event_supported:
                    event_language = event_supported[0]
        else:
            ui_language_in_event_locales = False

        if not event_language:
            event_language = ui_language

        # Sync event → UI only when the user's global language is also an event locale.
        if (
            request.event_language_enforce_ui
            and event_language
            and event_language != ui_language
            and event_language in ui_supported
            and ui_language_in_event_locales
        ):
            translation.activate(event_language)
            request.LANGUAGE_CODE = translation.get_language()
            request.ui_language = event_language

        request.event_language = event_language
        set_current_event_language(event_language)

        with suppress(zoneinfo.ZoneInfoNotFoundError):
            if hasattr(request, 'event') and request.event:
                tzname = request.event.timezone
            elif request.user.is_authenticated:
                tzname = request.user.timezone
            else:
                tzname = settings.TIME_ZONE
            timezone.activate(zoneinfo.ZoneInfo(tzname))
            request.timezone = tzname

    def _language_from_browser(self, request, supported):
        accept_value = request.headers.get('Accept-Language', '')
        for accept_lang, _ in parse_accept_lang_header(accept_value):
            if accept_lang == '*':
                break

            if not language_code_re.search(accept_lang):
                continue

            accept_lang = self._validate_language(accept_lang, supported)
            if accept_lang:
                return accept_lang

    def _language_from_cookie(self, request, supported, cookie_name=settings.LANGUAGE_COOKIE_NAME):
        cookie_value = request.COOKIES.get(cookie_name)
        return self._validate_language(cookie_value, supported)

    def _language_from_user(self, request, supported):
        if request.user.is_authenticated:
            return self._validate_language(request.user.locale, supported)

    def _language_from_request(self, request, supported):
        lang = request.GET.get('lang')
        if lang:
            lang = self._validate_language(lang, supported)
            if lang:
                request.COOKIES[settings.LANGUAGE_COOKIE_NAME] = lang
                return lang

    def _language_from_event(self, request, supported):
        if hasattr(request, 'event') and request.event:
            return self._validate_language(request.event.locale, supported)

    @staticmethod
    def _validate_language(value, supported):
        return validate_language(value, supported)
