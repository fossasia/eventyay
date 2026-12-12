"""Centralized platform branding resolution, localization, and icon validation."""

import json
import re
from typing import TypedDict

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as DefusedElementTree
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.db.utils import DatabaseError, InterfaceError, OperationalError, ProgrammingError
from django.templatetags.static import static
from django.utils.translation import get_language
from django.utils.translation import gettext_lazy as _
from i18nfield.strings import LazyI18nString
from redis.exceptions import RedisError

from eventyay.base.settings import GlobalSettingsObject
from eventyay.common.image import is_svg_filename, validate_image
from eventyay.common.urls import get_file_url_path


DEFAULT_PLATFORM_NAME = 'eventyay'
DEFAULT_PLATFORM_ICON_STATIC_PATH = 'pretixbase/img/eventyay-icon.svg'
PLATFORM_ICON_EXTENSIONS = ('.png', '.svg', '.webp', '.jpg', '.jpeg', '.gif')
PLATFORM_NAME_MAX_LENGTH = 150

SVG_DANGEROUS_STYLE_RE = re.compile(
    r'(javascript\s*:|vbscript\s*:|expression\s*\(|@import|url\s*\(\s*["\']?\s*(?:javascript:|vbscript:|data:|https?:|//))',
    flags=re.IGNORECASE,
)
SVG_EXTERNAL_OR_DANGEROUS_REF_RE = re.compile(
    r'^\s*(?:javascript:|vbscript:|data:|https?:|//)',
    flags=re.IGNORECASE,
)


class PlatformBranding(TypedDict):
    name: str
    translations: dict[str, str]
    default_language: str
    fallback_name: str
    icon_url: str
    default_icon_url: str
    has_custom_icon: bool


class VideoPlatformBranding(TypedDict):
    name: str
    translations: dict[str, str]
    defaultLanguage: str
    fallbackName: str
    iconUrl: str


def normalize_locale_code(code: str | None) -> str:
    return (code or '').strip().lower().replace('_', '-')


def get_request_ui_language(request) -> str | None:
    """Return the active UI language for ``request``, falling back to Django's active locale."""
    return getattr(request, 'ui_language', None) or get_language()


def get_default_platform_language() -> str:
    return normalize_locale_code(getattr(settings, 'LANGUAGE_CODE', 'en')) or 'en'


def get_fallback_platform_name() -> str:
    configured = (getattr(settings, 'INSTANCE_NAME', '') or '').strip()
    return configured or DEFAULT_PLATFORM_NAME


def get_default_platform_icon_url() -> str:
    return static(DEFAULT_PLATFORM_ICON_STATIC_PATH)


def extract_platform_name_translations(raw, default_lang: str | None = None) -> dict[str, str]:
    """Normalize a stored ``platform_name`` setting into a clean ``{locale: text}`` dict."""
    if raw is None:
        return {}
    if isinstance(raw, LazyI18nString):
        raw = raw.data
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return {}
        if stripped.startswith('{'):
            try:
                parsed = json.loads(stripped)
            except (ValueError, TypeError):
                parsed = None
            if isinstance(parsed, dict):
                raw = parsed
            else:
                return {default_lang or get_default_platform_language(): stripped}
        else:
            return {default_lang or get_default_platform_language(): stripped}
    if not isinstance(raw, dict):
        return {}

    cleaned: dict[str, str] = {}
    for locale, value in raw.items():
        if not isinstance(locale, str) or not isinstance(value, str):
            continue
        code = locale.strip()
        text = value.strip()
        if code and text:
            cleaned[code] = text
    return cleaned


def get_platform_name_translations(gs: GlobalSettingsObject | None = None) -> dict[str, str]:
    try:
        settings_proxy = (gs or GlobalSettingsObject()).settings
        raw = settings_proxy.get('platform_name', as_type=LazyI18nString)
    except (OperationalError, ProgrammingError):
        return {}
    return extract_platform_name_translations(raw)


LOCALE_ALIASES = {
    'ja': 'ja-jp',
    'ja-jp': 'ja',
    'fa': 'fa-ir',
    'fa-ir': 'fa',
    'ua': 'uk',
    'uk': 'ua',
}


def build_locale_candidates(code: str) -> tuple[str, ...]:
    normalized = normalize_locale_code(code)
    if not normalized:
        return ()
    candidates = [normalized]
    alias = LOCALE_ALIASES.get(normalized)
    if alias and alias not in candidates:
        candidates.append(alias)
    if '-' in normalized:
        base = normalized.split('-', 1)[0]
        if base and base not in candidates:
            candidates.append(base)
    return tuple(candidates)


def resolve_platform_name_from_translations(
    translations: dict[str, str],
    lang: str | None = None,
    default_lang: str | None = None,
    fallback: str | None = None,
) -> str:
    """Resolve the display platform name for ``lang`` with default-language fallback."""
    resolved_default = normalize_locale_code(default_lang or get_default_platform_language()) or 'en'
    resolved_fallback = (
        (fallback if fallback is not None else get_fallback_platform_name()).strip() or DEFAULT_PLATFORM_NAME
    )

    if not translations:
        return resolved_fallback

    normalized_map: dict[str, str] = {}
    for code, text in translations.items():
        norm_code = normalize_locale_code(code)
        stripped = (text or '').strip()
        if norm_code and stripped and norm_code not in normalized_map:
            normalized_map[norm_code] = stripped

    if not normalized_map:
        return resolved_fallback

    target = normalize_locale_code(lang or get_language() or resolved_default)
    for candidate in build_locale_candidates(target):
        if candidate in normalized_map:
            return normalized_map[candidate]

    for candidate in build_locale_candidates(resolved_default):
        if candidate in normalized_map:
            return normalized_map[candidate]

    if 'en' in normalized_map:
        return normalized_map['en']

    return resolved_fallback


def get_platform_name(lang: str | None = None, gs: GlobalSettingsObject | None = None) -> str:
    return resolve_platform_name_from_translations(
        get_platform_name_translations(gs=gs),
        lang=lang,
    )


def get_platform_icon_storage_path(gs: GlobalSettingsObject | None = None) -> str:
    try:
        settings_proxy = (gs or GlobalSettingsObject()).settings
        raw = settings_proxy.get('platform_icon', as_type=str, default='') or ''
    except (OperationalError, ProgrammingError):
        return ''
    return get_file_url_path(raw) or ''


def get_platform_icon_url(gs: GlobalSettingsObject | None = None) -> str:
    storage_path = get_platform_icon_storage_path(gs=gs)
    if storage_path:
        return default_storage.url(storage_path)
    return get_default_platform_icon_url()


def get_platform_branding(lang: str | None = None, gs: GlobalSettingsObject | None = None) -> PlatformBranding:
    gs_obj = gs or GlobalSettingsObject()
    translations = get_platform_name_translations(gs=gs_obj)
    default_lang = get_default_platform_language()
    fallback_name = get_fallback_platform_name()
    storage_path = get_platform_icon_storage_path(gs=gs_obj)
    default_icon_url = get_default_platform_icon_url()
    icon_url = default_storage.url(storage_path) if storage_path else default_icon_url

    return {
        'name': resolve_platform_name_from_translations(
            translations,
            lang=lang,
            default_lang=default_lang,
            fallback=fallback_name,
        ),
        'translations': translations,
        'default_language': default_lang,
        'fallback_name': fallback_name,
        'icon_url': icon_url,
        'default_icon_url': default_icon_url,
        'has_custom_icon': bool(storage_path),
    }


def get_safe_platform_branding_context(request=None) -> dict[str, object]:
    """Return branding template context, falling back to static defaults if DB/cache/storage fail."""
    lang = get_request_ui_language(request) if request is not None else None
    try:
        branding = get_platform_branding(lang=lang)
    except (DatabaseError, InterfaceError, OSError, RedisError):
        fallback_name = get_fallback_platform_name()
        default_icon_url = get_default_platform_icon_url()
        branding = {
            'name': fallback_name,
            'translations': {},
            'default_language': get_default_platform_language(),
            'fallback_name': fallback_name,
            'icon_url': default_icon_url,
            'default_icon_url': default_icon_url,
            'has_custom_icon': False,
        }
    return {
        'site_name': branding['name'],
        'platform_name': branding['name'],
        'platform_icon_url': branding['icon_url'],
        'platform_branding': branding,
    }


def get_video_platform_branding(
    lang: str | None = None, gs: GlobalSettingsObject | None = None
) -> VideoPlatformBranding:
    branding = get_platform_branding(lang=lang, gs=gs)
    return {
        'name': branding['name'],
        'translations': branding['translations'],
        'defaultLanguage': branding['default_language'],
        'fallbackName': branding['fallback_name'],
        'iconUrl': branding['icon_url'],
    }


def validate_platform_icon(uploaded_file) -> None:
    """Validate an uploaded platform icon for format integrity and SVG security."""
    try:
        validate_image(uploaded_file)
    except DefusedXmlException as exc:
        raise ValidationError(_('This SVG file contains disallowed content and cannot be uploaded.')) from exc

    filename = getattr(uploaded_file, 'name', '')
    if not is_svg_filename(filename):
        return

    if hasattr(uploaded_file, 'seek') and callable(uploaded_file.seek):
        uploaded_file.seek(0)
    content = uploaded_file.read()
    if hasattr(uploaded_file, 'seek') and callable(uploaded_file.seek):
        uploaded_file.seek(0)

    try:
        root = DefusedElementTree.fromstring(content)
    except DefusedXmlException as exc:
        raise ValidationError(_('This SVG file contains disallowed content and cannot be uploaded.')) from exc
    except DefusedElementTree.ParseError as exc:
        raise ValidationError(
            _('Upload a valid SVG image. The file you uploaded was either not an SVG or a corrupted SVG.')
        ) from exc

    for element in root.iter():
        local_tag = element.tag.rsplit('}', 1)[-1].lower()
        if local_tag == 'style':
            style_text = ''.join(element.itertext())
            if style_text and SVG_DANGEROUS_STYLE_RE.search(style_text):
                raise ValidationError(_('This SVG file contains disallowed content and cannot be uploaded.'))
        for attr_name, attr_value in element.attrib.items():
            attr_local = attr_name.rsplit('}', 1)[-1].lower()
            if attr_local == 'style' and SVG_DANGEROUS_STYLE_RE.search(attr_value):
                raise ValidationError(_('This SVG file contains disallowed content and cannot be uploaded.'))
            if attr_local in {'href', 'src', 'xlink:href'} and SVG_EXTERNAL_OR_DANGEROUS_REF_RE.match(attr_value):
                raise ValidationError(_('This SVG file contains disallowed content and cannot be uploaded.'))
