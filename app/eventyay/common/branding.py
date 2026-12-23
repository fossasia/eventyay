import json
import os
import re
import warnings
from io import BytesIO
from typing import TypedDict
from urllib.parse import unquote

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as DefusedET
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.db import OperationalError, ProgrammingError
from django.http import HttpRequest
from django.templatetags.static import static
from django.utils import translation
from django.utils.translation import gettext_lazy as _
from i18nfield.strings import LazyI18nString
from PIL import Image, UnidentifiedImageError

from eventyay.base.settings import GlobalSettingsObject
from eventyay.common.urls import get_file_url_path


DEFAULT_PLATFORM_NAME = 'eventyay'
DEFAULT_PLATFORM_ICON_STATIC = 'pretixbase/img/eventyay-icon.svg'
DEFAULT_PLATFORM_LOGO_STATIC = 'pretixbase/img/eventyay-logo.svg'
PLATFORM_NAME_SETTING = 'platform_name'
PLATFORM_ICON_SETTING = 'platform_icon'
PLATFORM_ICON_EXTENSIONS = ('.png', '.svg', '.webp')
MAX_PLATFORM_ICON_DIMENSION = 4096
REQUEST_BRANDING_CACHE_ATTR = '_eventyay_platform_branding'


class PlatformBranding(TypedDict):
    name: str
    names: dict[str, str]
    icon_url: str
    logo_url: str
    is_custom_icon: bool

FORBIDDEN_SVG_TAGS = frozenset({
    'script',
    'foreignobject',
    'iframe',
    'object',
    'embed',
    'applet',
    'audio',
    'video',
    'animate',
    'animatemotion',
    'animatetransform',
    'set',
})
SVG_DECLARED_ENCODING_RE = re.compile(r'\s*<\?xml\b[^>]*?\bencoding\s*=\s*["\']([^"\']*)["\']', re.IGNORECASE)
SVG_ALLOWED_ENCODINGS = frozenset({'utf-8', 'utf8', 'us-ascii', 'ascii'})
CSS_COMMENT_PATTERN = re.compile(r'/\*.*?\*/', re.DOTALL)
CSS_URL_PATTERN = re.compile(r'url\s*\(\s*[\'"]?([^\'"()\s]+)', re.IGNORECASE)
CSS_DANGEROUS_PATTERN = re.compile(r'expression\s*\(|@import', re.IGNORECASE)
CSS_PRESENTATION_ATTRS = frozenset({
    'style',
    'fill',
    'stroke',
    'filter',
    'clip-path',
    'mask',
    'marker-start',
    'marker-mid',
    'marker-end',
})


def has_unsafe_css_resource(css_text: str) -> bool:
    if not css_text:
        return False
    # Reject CSS backslash escapes (e.g. u\72l(...), \@import) that can obfuscate function names.
    if '\\' in css_text:
        return True
    normalized_css = CSS_COMMENT_PATTERN.sub('', css_text)
    if CSS_DANGEROUS_PATTERN.search(normalized_css):
        return True
    for match in CSS_URL_PATTERN.finditer(normalized_css):
        target = re.sub(r'[\x00-\x20]', '', unquote(match.group(1) or ''))
        if not target.startswith('#'):
            return True
    return False


def local_tag_name(tag: str) -> str:
    if '}' in tag:
        return tag.rsplit('}', 1)[-1].lower()
    return tag.lower()


def coerce_platform_name_storage(raw_value) -> dict | str | None:
    """Normalize a stored platform_name value to a dict, string, or None."""
    if raw_value is None or raw_value == '':
        return None
    if isinstance(raw_value, LazyI18nString):
        data = raw_value.data
        if isinstance(data, dict):
            return dict(data)
        return data
    if isinstance(raw_value, str):
        stripped = raw_value.strip()
        if stripped.startswith('{'):
            try:
                parsed = json.loads(stripped)
            except (json.JSONDecodeError, TypeError):
                return stripped
            return parsed
        return stripped
    if isinstance(raw_value, dict):
        return dict(raw_value)
    return raw_value


def resolve_i18n_platform_name(raw_value, locale: str | None = None) -> str:
    """Resolve a localized platform name with fallback to the default platform language."""
    data = coerce_platform_name_storage(raw_value)
    if not data:
        return ''
    if isinstance(data, str):
        return data.strip()
    if not isinstance(data, dict):
        return str(data).strip()

    normalized = {k.lower(): (v or '').strip() for k, v in data.items() if isinstance(k, str)}

    active_locale = (locale or translation.get_language() or '').lower()
    default_locale = (getattr(settings, 'LANGUAGE_CODE', 'en') or 'en').lower()

    candidates = []
    for code in (active_locale, default_locale):
        if code:
            candidates.append(code)
            if '-' in code:
                candidates.append(code.split('-', 1)[0])
            if '_' in code:
                candidates.append(code.split('_', 1)[0])

    for candidate in candidates:
        value = normalized.get(candidate)
        if value:
            return value

    for value in normalized.values():
        if value:
            return value
    return ''


def get_default_platform_name() -> str:
    instance_name = (getattr(settings, 'INSTANCE_NAME', '') or '').strip()
    return instance_name or DEFAULT_PLATFORM_NAME


def get_platform_name(locale: str | None = None, global_settings=None) -> str:
    try:
        gs = global_settings if global_settings is not None else GlobalSettingsObject().settings
        raw_name = gs.get(PLATFORM_NAME_SETTING, as_type=LazyI18nString)
    except (OperationalError, ProgrammingError):
        raw_name = None
    resolved = resolve_i18n_platform_name(raw_name, locale=locale)
    return resolved or get_default_platform_name()


def get_platform_icon_path(global_settings=None) -> str | None:
    try:
        gs = global_settings if global_settings is not None else GlobalSettingsObject().settings
        raw_icon = gs.get(PLATFORM_ICON_SETTING, as_type=str, default='') or ''
    except (OperationalError, ProgrammingError):
        return None
    return get_file_url_path(raw_icon)


def get_platform_icon_url(global_settings=None) -> str:
    icon_path = get_platform_icon_path(global_settings=global_settings)
    if icon_path:
        try:
            return default_storage.url(icon_path)
        except (OSError, ValueError, NotImplementedError):
            pass
    return static(DEFAULT_PLATFORM_ICON_STATIC)


def get_platform_name_map(global_settings=None) -> dict[str, str]:
    """Return a normalized {locale_lower: name} mapping of configured platform name translations."""
    try:
        gs = global_settings if global_settings is not None else GlobalSettingsObject().settings
        raw_name = gs.get(PLATFORM_NAME_SETTING, as_type=LazyI18nString)
    except (OperationalError, ProgrammingError):
        return {}
    data = coerce_platform_name_storage(raw_name)
    if isinstance(data, dict):
        return {
            k.lower(): (v or '').strip()
            for k, v in data.items()
            if isinstance(k, str) and (v or '').strip()
        }
    if isinstance(data, str) and data.strip():
        default_locale = (getattr(settings, 'LANGUAGE_CODE', 'en') or 'en').lower()
        return {default_locale: data.strip()}
    return {}


def get_platform_branding(locale: str | None = None, global_settings=None) -> PlatformBranding:
    default_logo_url = static(DEFAULT_PLATFORM_LOGO_STATIC)
    try:
        gs = global_settings if global_settings is not None else GlobalSettingsObject().settings
    except (OperationalError, ProgrammingError):
        return {
            'name': get_default_platform_name(),
            'names': {},
            'icon_url': static(DEFAULT_PLATFORM_ICON_STATIC),
            'logo_url': default_logo_url,
            'is_custom_icon': False,
        }
    default_icon_url = static(DEFAULT_PLATFORM_ICON_STATIC)
    icon_path = get_platform_icon_path(global_settings=gs)
    icon_url = default_icon_url
    logo_url = default_logo_url
    is_custom_icon = False
    if icon_path:
        try:
            icon_url = default_storage.url(icon_path)
            logo_url = icon_url
            is_custom_icon = True
        except (OSError, ValueError, NotImplementedError):
            pass
    return {
        'name': get_platform_name(locale=locale, global_settings=gs),
        'names': get_platform_name_map(global_settings=gs),
        'icon_url': icon_url,
        'logo_url': logo_url,
        'is_custom_icon': is_custom_icon,
    }


def get_platform_branding_for_request(request: HttpRequest, locale: str | None = None) -> PlatformBranding:
    """Return branding for this request, reusing a cached lookup when the locale matches."""
    resolved_locale = locale if locale is not None else getattr(request, 'LANGUAGE_CODE', None)
    cache_key = resolved_locale or ''
    cached = getattr(request, REQUEST_BRANDING_CACHE_ATTR, None)
    if isinstance(cached, tuple) and len(cached) == 2 and cached[0] == cache_key:
        return cached[1]
    branding = get_platform_branding(locale=resolved_locale)
    setattr(request, REQUEST_BRANDING_CACHE_ATTR, (cache_key, branding))
    return branding


def validate_svg_content(raw_bytes: bytes) -> None:
    """Reject malformed SVGs, XXE/entity declarations, scripts, event handlers, and unsafe URIs."""
    # XML parsers also accept UTF-16 and other declared encodings, which would hide
    # markup from the text checks below; only UTF-8 is scanned, parsed and stored.
    try:
        text = raw_bytes.decode('utf-8-sig')
    except UnicodeDecodeError as exc:
        raise ValidationError(_('The uploaded SVG file must be UTF-8 encoded.')) from exc
    declared = SVG_DECLARED_ENCODING_RE.match(text)
    if '\x00' in text or (declared and declared.group(1).lower() not in SVG_ALLOWED_ENCODINGS):
        raise ValidationError(_('The uploaded SVG file must be UTF-8 encoded.'))
    if re.search(r'<\?\s*xml-stylesheet\b', text, re.IGNORECASE):
        raise ValidationError(_('The uploaded SVG file contains disallowed stylesheet processing instructions.'))

    try:
        root = DefusedET.fromstring(text)
    except (DefusedXmlException, DefusedET.ParseError, ValueError) as exc:
        raise ValidationError(_('The uploaded SVG file is invalid or contains unsafe XML constructs.')) from exc

    if local_tag_name(root.tag) != 'svg':
        raise ValidationError(_('The uploaded SVG file must have an <svg> root element.'))

    for elem in root.iter():
        tag = local_tag_name(elem.tag)
        if tag in FORBIDDEN_SVG_TAGS:
            raise ValidationError(_('The uploaded SVG file contains disallowed active content.'))
        if tag == 'style' and has_unsafe_css_resource(''.join(elem.itertext())):
            raise ValidationError(_('The uploaded SVG file contains disallowed CSS directives.'))
        for attr_name, attr_value in elem.attrib.items():
            clean_attr = local_tag_name(attr_name)
            if clean_attr.startswith('on'):
                raise ValidationError(_('The uploaded SVG file contains disallowed event handler attributes.'))
            if clean_attr in ('href', 'src', 'action', 'formaction'):
                decoded_val = re.sub(r'[\x00-\x20]', '', unquote(attr_value or ''))
                if decoded_val and not decoded_val.startswith('#'):
                    raise ValidationError(_('The uploaded SVG file contains disallowed external or script links.'))
            if clean_attr in CSS_PRESENTATION_ATTRS and has_unsafe_css_resource(attr_value or ''):
                raise ValidationError(_('The uploaded SVG file contains disallowed CSS directives.'))


def validate_platform_icon(uploaded_file) -> None:
    """Validate uploaded platform icon format and content (PNG, WebP, or safe SVG)."""
    ext = os.path.splitext(uploaded_file.name or '')[1].lower()
    if ext not in PLATFORM_ICON_EXTENSIONS:
        raise ValidationError(_('Unsupported icon format. Please upload a PNG, SVG, or WebP image.'))

    pos = uploaded_file.tell() if hasattr(uploaded_file, 'tell') else None
    try:
        if hasattr(uploaded_file, 'seek'):
            uploaded_file.seek(0)
        raw_bytes = uploaded_file.read()
        if not raw_bytes:
            raise ValidationError(_('The uploaded icon file is empty.'))

        if ext == '.svg':
            validate_svg_content(raw_bytes)
        else:
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter('error', Image.DecompressionBombWarning)
                    with Image.open(BytesIO(raw_bytes)) as img:
                        img_format = (img.format or '').upper()
                        width, height = img.size
                        if width > MAX_PLATFORM_ICON_DIMENSION or height > MAX_PLATFORM_ICON_DIMENSION:
                            raise ValidationError(
                                _(
                                    'The uploaded icon dimensions exceed the maximum allowed size '
                                    '({max_dim}x{max_dim}px).'
                                ).format(
                                    max_dim=MAX_PLATFORM_ICON_DIMENSION,
                                )
                            )
                        img.verify()
            except (
                UnidentifiedImageError,
                Image.DecompressionBombError,
                Image.DecompressionBombWarning,
                OSError,
                ValueError,
            ) as exc:
                raise ValidationError(_('The uploaded file is not a valid image.')) from exc
            if (ext == '.png' and img_format != 'PNG') or (ext == '.webp' and img_format != 'WEBP'):
                raise ValidationError(_('The file content does not match its extension.'))
    finally:
        if pos is not None and hasattr(uploaded_file, 'seek'):
            uploaded_file.seek(pos)
