import logging
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings
from django.core.files.storage import default_storage
from django.http import Http404, HttpRequest
from django.templatetags.static import static
from django.urls import Resolver404, resolve
from django.utils import translation
from django.utils.translation import gettext_lazy as _
from django_scopes import get_scope
from i18nfield.strings import LazyI18nString

from eventyay.base.meetup import has_video_stream, is_meetup_event
from eventyay.base.models.settings import GlobalSettings
from eventyay.base.settings import GlobalSettingsObject
from eventyay.cfp.signals import footer_link, html_head
from eventyay.common.urls import get_file_url_path, is_http_url
from eventyay.helpers.formats.variants import get_day_month_date_format
from eventyay.helpers.i18n import get_html_locale, get_javascript_format, get_moment_locale, is_rtl

from .language import get_ui_language_options
from .text.phrases import phrases


logger = logging.getLogger(__name__)

_DEFAULT_PLATFORM_ICON = 'pretixbase/img/eventyay-icon.svg'
_LOCALE_ALIASES = {'ja': 'ja-jp', 'ja-jp': 'ja', 'fa': 'fa-ir', 'fa-ir': 'fa', 'uk': 'ua', 'ua': 'uk'}


def _normalize_branding_locale(locale: str | None) -> str:
    if not locale:
        return ''
    return locale.replace('_', '-').lower()


def _branding_locale_candidates(locale: str | None) -> list[str]:
    normalized = _normalize_branding_locale(locale)
    if not normalized:
        return []
    candidates: list[str] = []
    seen: set[str] = set()

    def add(code: str) -> None:
        code = _normalize_branding_locale(code)
        if code and code not in seen:
            seen.add(code)
            candidates.append(code)

    add(normalized)
    alias = _LOCALE_ALIASES.get(normalized)
    if alias:
        add(alias)
    if '-' in normalized:
        add(normalized.split('-')[0])
    return candidates


def _configured_platform_name() -> LazyI18nString | None:
    value = GlobalSettingsObject().settings.get('platform_name', default=None)
    if not isinstance(value, LazyI18nString) or not value.data:
        return None
    if not any(str(text).strip() for text in value.data.values()):
        return None
    return value


def _platform_name_from_i18n(i18n: LazyI18nString, locale: str | None) -> str | None:
    for candidate in _branding_locale_candidates(locale):
        text = i18n.localize(candidate)
        if text and str(text).strip():
            return str(text).strip()
    for text in i18n.data.values():
        if text and str(text).strip():
            return str(text).strip()
    return None


def resolve_platform_name(locale: str | None = None, *, request: HttpRequest | None = None) -> str:
    if request is not None:
        locale = getattr(request, 'ui_language', None) or getattr(request, 'LANGUAGE_CODE', None) or locale
    if locale is None:
        locale = translation.get_language() or settings.LANGUAGE_CODE

    i18n = _configured_platform_name()
    if i18n:
        resolved = _platform_name_from_i18n(i18n, locale)
        if resolved:
            return resolved
        default_resolved = _platform_name_from_i18n(i18n, settings.LANGUAGE_CODE)
        if default_resolved:
            return default_resolved

    instance_name = (settings.INSTANCE_NAME or '').strip()
    return instance_name or 'eventyay'


def resolve_platform_icon_url() -> str:
    stored = GlobalSettingsObject().settings.get('platform_icon', default=None)
    path: str | None = None
    if isinstance(stored, str) and stored.strip():
        path = stored.strip()
    elif stored is not None and hasattr(stored, 'name'):
        path = str(stored.name)

    if path:
        if is_http_url(path):
            return path
        file_path = get_file_url_path(path) if path.startswith('file:') else path
        if file_path:
            try:
                return default_storage.url(file_path)
            except OSError:
                pass
    return static(_DEFAULT_PLATFORM_ICON)


@dataclass(frozen=True)
class PlatformBranding:
    name: str
    icon_url: str


def resolve_platform_branding(*, request: HttpRequest | None = None) -> PlatformBranding:
    return PlatformBranding(
        name=resolve_platform_name(request=request),
        icon_url=resolve_platform_icon_url(),
    )


def platform_branding_video_payload() -> dict[str, Any]:
    names: dict[str, str] = {}
    value = GlobalSettingsObject().settings.get('platform_name', default=None)
    if isinstance(value, LazyI18nString) and value.data:
        for locale, text in value.data.items():
            if text and str(text).strip():
                names[_normalize_branding_locale(locale) or locale] = str(text).strip()
    instance_name = (settings.INSTANCE_NAME or '').strip()
    return {
        'names': names,
        'fallback': instance_name or 'eventyay',
        'iconUrl': resolve_platform_icon_url(),
        'defaultIconUrl': static(_DEFAULT_PLATFORM_ICON),
    }


def add_events(request: HttpRequest):
    if (
        request.resolver_match
        and set(request.resolver_match.namespaces) & {'orga', 'plugins'}
        and not request.user.is_anonymous
    ):
        try:
            url = resolve(request.path_info)
            url_name = url.url_name
            url_namespace = url.namespace
        except Http404:  # pragma: no cover
            url_name = ''
            url_namespace = ''
        return {'url_name': url_name, 'url_namespace': url_namespace}
    return {}


def locale_context(request):
    cal_static_dir = Path(__file__).parent.parent.joinpath('static', 'vendored', 'fullcalendar', 'locales')
    AVAILABLE_CALENDAR_LOCALES = tuple(
        f.name.removesuffix('.global.min.js') for f in cal_static_dir.rglob('*.global.min.js')
    )
    language_options = get_ui_language_options()

    context = {
        'js_date_format': get_javascript_format('DATE_INPUT_FORMATS'),
        'js_datetime_format': get_javascript_format('DATETIME_INPUT_FORMATS'),
        'js_locale': get_moment_locale(),
        'quotation_open': phrases.base.quotation_open,
        'quotation_close': phrases.base.quotation_close,
        'DAY_MONTH_DATE_FORMAT': get_day_month_date_format(),
        'rtl': is_rtl(getattr(request, 'LANGUAGE_CODE', 'en')),
        'AVAILABLE_CALENDAR_LOCALES': AVAILABLE_CALENDAR_LOCALES,
        'language_options': language_options,
    }

    context['html_locale'] = get_html_locale()
    return context


def main_site_route_exists(url: str) -> bool:
    """Return whether a main-site path has a route of its own, not the organizer catch-all."""
    if not url.startswith('/') or url.startswith('//'):
        return True
    path = urlsplit(url).path
    for candidate in (path, path if path.endswith('/') else f'{path}/'):
        try:
            match = resolve(candidate, urlconf=settings.ROOT_URLCONF)
        except Resolver404:
            continue
        return 'organizer' not in match.kwargs
    return False


def messages(request):
    return {'phrases': phrases}


def _platform_branding_context(request: HttpRequest) -> dict[str, str]:
    cache_attr = '_eventyay_platform_branding'
    cached = getattr(request, cache_attr, None)
    if cached is None:
        branding = resolve_platform_branding(request=request)
        cached = {
            'platform_name': branding.name,
            'platform_icon_url': branding.icon_url,
        }
        setattr(request, cache_attr, cached)
    return cached


def system_information(request):
    context = {
        'INSTANCE_NAME': settings.INSTANCE_NAME,
        **_platform_branding_context(request),
    }
    _footer = []
    _head = []
    event = getattr(request, 'event', None)

    if not request.path.startswith('/orga/'):
        context['footer_links'] = []
        context['header_links'] = []

        if event and get_scope():
            context['footer_links'] = [
                {'label': link.label, 'url': link.url} for link in event.extra_links.all() if link.role == 'footer'
            ]
            context['header_links'] = [
                {'label': link.label, 'url': link.url} for link in event.extra_links.all() if link.role == 'header'
            ]
            is_meetup = is_meetup_event(event)
            context['is_meetup_event'] = is_meetup

            if is_meetup:
                context['show_online_video_link'] = has_video_stream(event)
            else:
                context['show_online_video_link'] = (
                    bool(event.settings.venueless_url) and event.settings.get('venueless_show_public_link', False)
                )
        for __, response in footer_link.send(event, request=request):
            if isinstance(response, list):
                _footer += response
            else:  # pragma: no cover
                _footer.append(response)
                warnings.warn(
                    'Please return a list in your footer_link signal receiver, not a dictionary.',
                    DeprecationWarning,
                )
        context['footer_links'] += _footer

        if event and get_scope():
            for _receiver, response in html_head.send(event, request=request):
                _head.append(response)
            context['html_head'] = ''.join(_head)

    # Load core platform footer links from GlobalSettings
    gs = GlobalSettingsObject().settings
    core_footer_items = [
        ('events', _('Events'), '/upcoming'),
        ('terms', _('Terms'), '/terms'),
        ('privacy', _('Privacy'), '/privacy'),
        ('pricing', _('Pricing'), '/pricing'),
        ('documentation', _('Documentation'), 'https://docs.eventyay.com'),
        ('support', _('Support'), '/support'),
    ]

    core_footer_links = []
    for key, label, default_url in core_footer_items:
        enabled = gs.get(f'footer_link_{key}_enabled', as_type=bool, default=True)
        url = gs.get(f'footer_link_{key}_url', as_type=str, default=default_url).strip()
        if key == 'pricing' and not main_site_route_exists(url):
            # Core has no pricing page; a plugin such as eventyay-business provides it.
            continue
        if enabled and url:
            core_footer_links.append({
                'key': key,
                'label': label,
                'url': url,
                'target_blank': url.startswith('http://') or url.startswith('https://'),
            })

    context['core_footer_links'] = core_footer_links

    if settings.DEBUG:
        context['development_mode'] = True
        context['eventyay_version'] = settings.EVENTYAY_VERSION

    context['warning_update_available'] = False
    context['base_path'] = settings.BASE_PATH
    user = getattr(request, 'user', None)
    if user and not user.is_anonymous and getattr(user, 'is_administrator', False) and request.path.startswith('/orga'):
        gs_obj = GlobalSettings()
        if gs_obj.settings.update_check_result_warning:
            context['warning_update_available'] = True
    return context
