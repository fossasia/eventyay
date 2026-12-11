"""Video SPA theme derived from Common Settings plus stored event.config['theme']."""

import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.utils import timezone, translation
from django.utils.dateformat import format as format_date_value
from django.utils.formats import date_format
from django.utils.translation import gettext
from django_scopes import scope

from eventyay.base.models import Event
from eventyay.helpers.timezone import format_timezone_name
from eventyay.multidomain.urlreverse import eventreverse, mainreverse
from eventyay.presale.style import SYSTEM_FONTS, get_fonts, get_font_stylesheet, resolve_font

_VALID_VIDEO_HEADER_PATTERNS = frozenset(
    key for key, _label in Event.HEADER_PATTERN_CHOICES if key
)

_VALID_HEX_6 = re.compile(r'^#[0-9a-f]{6}$')

# Match tickets/talk sidebars (pretixcontrol/orga); not driven by primary colour.
PLATFORM_SIDEBAR_BG = '#f8f8f8'


def normalize_video_theme_hex(value, fallback='#2185d0'):
    """Normalize to lowercase #rrggbb for the video SPA (theme.js); invalid values use fallback."""
    fb = fallback.lower() if isinstance(fallback, str) else '#2185d0'
    if not _VALID_HEX_6.match(fb):
        fb = '#2185d0'

    if value is None:
        return fb
    v = str(value).strip().lower()
    if not v:
        return fb
    if not v.startswith('#'):
        v = f'#{v.lstrip("#")}'

    candidate = None
    if len(v) == 4 and v.startswith('#'):
        candidate = f'#{v[1]}{v[1]}{v[2]}{v[2]}{v[3]}{v[3]}'
    elif len(v) == 7:
        candidate = v

    if candidate and _VALID_HEX_6.match(candidate):
        return candidate
    return fb


def build_video_typography_for_event(event):
    """Typography tokens shared with presale/agenda (Common Settings primary_font)."""
    resolved_font, font_family_value = resolve_font(event)
    typography = {
        'settings_css_url': str(event.urls.settings_css),
    }
    if font_family_value:
        typography['font_family'] = font_family_value
        typography['font_family_title'] = font_family_value
    if resolved_font and resolved_font not in SYSTEM_FONTS:
        fonts_dict = get_fonts()
        if resolved_font in fonts_dict:
            typography['font_stylesheet'] = get_font_stylesheet(
                resolved_font,
                fonts=fonts_dict,
                for_sass=False,
            )
    return typography


def get_video_navigation_background_color(event):
    """Navigation background for the video sidebar and top navbar (legacy key supported)."""
    return (
        event.settings.get('video_navigation_background_color')
        or event.settings.get('video_sidebar_background_color')
    )


def resolve_custom_video_navigation_background(event):
    """
    Custom navigation background when explicitly configured.

    Empty and the legacy platform default (#f8f8f8) mean unset so the navbar
    can fall back to header/primary colours.
    """
    raw = get_video_navigation_background_color(event)
    if not raw or not str(raw).strip():
        return None
    normalized = normalize_video_theme_hex(raw, PLATFORM_SIDEBAR_BG)
    if normalized == PLATFORM_SIDEBAR_BG:
        return None
    return normalized


def video_header_theme_for_event(event):
    """Pattern and large-logo flag the Video landing band shares with the start page."""
    display_settings = event.display_settings
    pattern = ''
    if isinstance(display_settings, dict):
        candidate = display_settings.get('header_pattern') or ''
        if isinstance(candidate, str) and candidate in _VALID_VIDEO_HEADER_PATTERNS:
            pattern = candidate
    return {
        'pattern': pattern,
        'logo_large': bool(event.settings.get('logo_image_large')),
    }


def build_video_theme_for_event(event):
    """
    Theme payload for the video SPA injection and world.config.get.

    Video navigation colours apply to the rooms sidebar and top navbar when
    configured. Otherwise the navbar uses header/primary colours and the
    sidebar uses the platform default light style. Landing-page hero colours
    always follow Common Settings (primary, header colours).
    Remaining keys are taken from event.config['theme'] (identicons, text
    overwrites, stream offline image, custom css flag, etc.).
    """
    cfg = event.config or {}
    stored = cfg.get('theme')
    if not isinstance(stored, dict):
        stored = {}
    out = {**stored}

    primary = normalize_video_theme_hex(event.visible_primary_color, '#2185d0')
    page_bg = event.settings.get('theme_color_background') or '#ffffff'
    bbb_bg = normalize_video_theme_hex(page_bg, '#ffffff')
    nav_bg_custom = resolve_custom_video_navigation_background(event)
    sidebar_bg = nav_bg_custom or PLATFORM_SIDEBAR_BG
    header_background = event.settings.get('header_background_color')
    header_text = event.settings.get('header_text_color')

    existing_colors = out.get('colors')
    if not isinstance(existing_colors, dict):
        existing_colors = {}
    else:
        existing_colors = {**existing_colors}
    # Landing/about hero must follow Common Settings, not stored theme overrides.
    existing_colors.pop('header_background', None)
    existing_colors.pop('header_text', None)

    colors = {
        **existing_colors,
        'primary': primary,
        'sidebar': sidebar_bg,
        'sidebar_text': event.settings.get('video_sidebar_text_color') or '#000000',
        'sidebar_hover': event.settings.get('video_sidebar_hover_color') or '#2185d0',
        'bbb_background': bbb_bg,
        'header_background': normalize_video_theme_hex(header_background or primary, primary),
        'header_text': normalize_video_theme_hex(header_text or '#ffffff', '#ffffff'),
    }
    if nav_bg_custom:
        colors['navigation_background'] = nav_bg_custom
        colors['navigation_text'] = normalize_video_theme_hex(
            event.settings.get('video_sidebar_text_color') or header_text or '#ffffff',
            '#ffffff',
        )
    out['colors'] = colors

    navigation = {
        'presale_home_url': str(event.urls.base),
        'site_home_url': mainreverse('presale:index'),
        'organizer_link_back': bool(event.settings.get('organizer_link_back')),
    }
    organizer = getattr(event, 'organizer', None)
    if organizer is not None:
        navigation['organizer_name'] = str(organizer.name)
        navigation['organizer_presale_url'] = str(eventreverse(organizer, 'presale:organizer.index'))
    out['navigation'] = navigation
    out['typography'] = build_video_typography_for_event(event)
    out['header'] = video_header_theme_for_event(event)

    return out


def public_event_name_translations(event):
    """Event title strings keyed by language, matching the start page name field."""
    raw = getattr(event.name, 'data', event.name)
    if isinstance(raw, dict):
        return {str(key): str(value) for key, value in raw.items() if value}
    text = str(event.name or '').strip()
    if not text:
        return {}
    return {event.locale or settings.LANGUAGE_CODE: text}


def _header_timezone(event):
    tz_name = str(event.settings.timezone or settings.TIME_ZONE)
    try:
        return tz_name, ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return 'UTC', ZoneInfo('UTC')


def _public_header_line(moment, tz_name, show_times, prefix):
    """Same text as the start page: weekday, day month, year, optional time and label."""
    date_part = format_date_value(moment, 'l, j F, Y')
    if show_times:
        text = f'{date_part} {date_format(moment, "TIME_FORMAT")} ({format_timezone_name(tz_name)})'
    else:
        text = date_part
    if prefix:
        return f'{gettext("To")} {text}'
    return text


def public_header_lines_for_event(event):
    """Start and end lines for every UI language, using the start page's date rules."""
    start = event.date_from
    if start is None:
        return {}
    tz_name, tz = _header_timezone(event)
    show_times = bool(event.settings.show_times)
    show_date_to = bool(event.settings.show_date_to)
    start_local = start.astimezone(tz)
    end = event.date_to
    end_local = end.astimezone(tz) if end is not None else None
    include_end = bool(show_date_to and end_local and end_local.date() != start_local.date())
    lines = {}
    for code, _label in settings.LANGUAGES:
        with translation.override(code), timezone.override(tz):
            lines[code] = {
                'start': _public_header_line(start_local, tz_name, show_times, prefix=False),
                'end': _public_header_line(end_local, tz_name, show_times, prefix=True) if include_end else '',
            }
    return lines


def public_video_header_context(event):
    """Localized title and date lines the Video landing header shares with the start page."""
    with scope(event=event):
        return {
            'eventNames': public_event_name_translations(event),
            'eventLocale': event.locale or '',
            'eventLocales': list(event.locales),
            'publicHeaderLines': public_header_lines_for_event(event),
        }
