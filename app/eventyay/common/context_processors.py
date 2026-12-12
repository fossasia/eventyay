import logging
import warnings
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings
from django.http import Http404, HttpRequest
from django.urls import Resolver404, resolve
from django.utils.translation import gettext_lazy as _
from django_scopes import get_scope

from eventyay.base.meetup import has_video_stream, is_meetup_event
from eventyay.base.models.settings import GlobalSettings
from eventyay.base.settings import GlobalSettingsObject
from eventyay.cfp.signals import footer_link, html_head
from eventyay.common.branding import get_platform_branding, get_request_ui_language
from eventyay.helpers.formats.variants import get_day_month_date_format
from eventyay.helpers.i18n import get_html_locale, get_javascript_format, get_moment_locale, is_rtl

from .language import get_ui_language_options
from .text.phrases import phrases

logger = logging.getLogger(__name__)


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


def system_information(request):
    gs_obj_global = GlobalSettingsObject()
    branding = get_platform_branding(lang=get_request_ui_language(request), gs=gs_obj_global)
    context = {
        'INSTANCE_NAME': branding['name'],
        'site_name': branding['name'],
        'platform_name': branding['name'],
        'platform_icon_url': branding['icon_url'],
        'platform_branding': branding,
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
    gs = gs_obj_global.settings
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
