from urllib.parse import urlsplit

from django import template
from django.urls import reverse
from django.utils.html import json_script
from django.utils.translation import get_language, gettext

from eventyay.base.models.privacy import (
    ConsentCategory,
    ConsentProvider,
    ConsentRecord,
    enabled_consent_categories,
    published_services,
)
from eventyay.base.settings import GlobalSettingsObject


register = template.Library()

CONFIG_ELEMENT_ID = 'klaro-config'


def public_http_url(value):
    """
    Return ``value`` only when it is an absolute http(s) URL, else ``''``.

    Policy URLs end up in ``href`` attributes on every public page. The settings
    form validates them, but values stored before that validation existed (or
    written outside the form) must still never reach visitors as, for example,
    a ``javascript:`` link.
    """
    value = (value or '').strip()
    parts = urlsplit(value)
    if parts.scheme.lower() in ('http', 'https') and parts.netloc:
        return value
    return ''


def build_klaro_translations(lang):
    """
    Build Klaro's ``translations`` mapping from active Django gettext strings.
    """
    return {
        lang: {
            'acceptAll': gettext('Accept all'),
            'acceptSelected': gettext('Accept selected'),
            'decline': gettext('Reject non-essential'),
            'ok': gettext('Accept all'),
            'close': gettext('Close'),
            'save': gettext('Save'),
            'consentNotice': {
                'title': gettext('Privacy settings'),
                'description': gettext(
                    'We use essential cookies to keep this site working, and optional cookies '
                    'only with your consent. You can change your choices at any time.'
                ),
                'learnMore': gettext('Customize'),
                'imprint': gettext('Legal notice'),
            },
            'consentModal': {
                'title': gettext('Privacy settings'),
                'description': gettext(
                    'Choose which categories of cookies and third-party services you allow.'
                ),
                'privacyPolicy': {
                    'name': gettext('Privacy Policy'),
                    'text': gettext('To learn more, please read our {privacyPolicy}.'),
                },
            },
            'purposes': {
                ConsentCategory.NECESSARY.value: {
                    'title': gettext('Strictly necessary'),
                    'description': gettext('Required for core site functionality and security.'),
                },
                ConsentCategory.FUNCTIONAL.value: {
                    'title': gettext('Functional'),
                    'description': gettext('Remembers preferences and optional interface features.'),
                },
                ConsentCategory.ANALYTICS.value: {
                    'title': gettext('Analytics'),
                    'description': gettext('Helps us understand how visitors use the platform.'),
                },
                ConsentCategory.MARKETING.value: {
                    'title': gettext('Marketing'),
                    'description': gettext('Supports promotional measurement and campaigns.'),
                },
                ConsentCategory.EMBED.value: {
                    'title': gettext('Embedded content'),
                    'description': gettext('Loads external videos, livestreams, and widgets.'),
                },
            },
            'purposeItem': {
                'service': gettext('service'),
                'services': gettext('services'),
            },
            'service': {
                'required': {
                    'title': gettext('(always active)'),
                    'description': gettext('This service is always required.'),
                },
                'purposes': gettext('Categories'),
                'purpose': gettext('Category'),
            },
        }
    }


def _active_provider(settings):
    """Return the active consent provider slug, defaulting to ``disabled``."""
    return settings.get('privacy_consent_provider') or ConsentProvider.DISABLED


def _legal_links_from_settings(settings):
    """Return validated legal links rendered by consent.js."""
    links = []
    privacy_url = public_http_url(settings.get('privacy_policy_url'))
    if privacy_url:
        links.append({'url': privacy_url, 'label': gettext('Privacy Policy'), 'inModal': False})
    cookie_policy_url = public_http_url(settings.get('privacy_cookie_policy_url'))
    if cookie_policy_url:
        links.append({'url': cookie_policy_url, 'label': gettext('Cookie Policy'), 'inModal': True})
    terms_url = public_http_url(settings.get('privacy_terms_url'))
    if terms_url:
        links.append({'url': terms_url, 'label': gettext('Terms of Service'), 'inModal': True})
    return links


def build_consent_config(user=None):
    """
    Build the Klaro configuration from admin settings and the service registry.

    Returns ``None`` when the built-in banner is not the active provider, so
    templates can skip rendering the consent layer entirely.
    """
    gs = GlobalSettingsObject()
    settings = gs.settings
    provider = _active_provider(settings)

    if provider != ConsentProvider.KLARO:
        return None

    lang = (get_language() or 'en').split('-')[0]
    config = {
        'elementID': 'klaro',
        'storageMethod': 'cookie',
        'cookieName': 'eventyay_consent',
        'lang': lang,
        # Klaro links this from the preference modal.
        'privacyPolicy': public_http_url(settings.get('privacy_policy_url')),
        # Opt-in: Klaro reports no consent for optional services until accepted.
        'default': False,
        'mustConsent': False,
        'acceptAll': True,
        'hideDeclineAll': False,
        'purposes': [ConsentCategory.NECESSARY.value] + enabled_consent_categories(settings),
        'services': [service.serialize_public() for service in published_services(settings)],
        'translations': build_klaro_translations(lang),
    }

    # Klaro has no built-in cookie policy or terms option, so consent.js adds
    # these links to the notice and preference modal. Klaro ignores unknown keys.
    cookie_policy_url = public_http_url(settings.get('privacy_cookie_policy_url'))
    if cookie_policy_url:
        config['eventyayCookiePolicy'] = {'url': cookie_policy_url, 'label': gettext('Cookie Policy')}

    legal_links = _legal_links_from_settings(settings)
    if legal_links:
        config['eventyayLegalLinks'] = legal_links

    # Authenticated users persist consent server-side and sync across logins.
    # Anonymous visitors remain strictly in the local Klaro cookie.
    if user and getattr(user, 'is_authenticated', False):
        latest = ConsentRecord.latest_for_user(user)
        config['eventyaySync'] = {
            'apiUrl': reverse('eventyay_common:account.privacy.api'),
            'consentVersion': str(settings.get('privacy_consent_version') or '1'),
            'savedCategories': dict(latest.categories or {}) if latest else None,
            'savedAt': latest.timestamp.isoformat() if latest else None,
        }

    return config


@register.simple_tag(takes_context=True)
def consent_config(context=None):
    """
    Render the Klaro configuration as a JSON ``<script>`` element.

    Service titles and purposes are administrator-supplied, so the payload is
    written with ``json_script``: it escapes ``<``, ``>`` and ``&`` as unicode
    escapes, which keeps a value containing ``</script>`` from closing the
    element early and injecting markup into every public page.
    """
    request = context.get('request') if context else None
    user = getattr(request, 'user', None)
    config = build_consent_config(user=user)
    if config is None:
        return None
    return json_script(config, CONFIG_ELEMENT_ID)


@register.simple_tag
def consent_provider():
    """Return the active consent provider key."""
    return _active_provider(GlobalSettingsObject().settings)


@register.simple_tag
def privacy_policy_url():
    """The Privacy Policy URL, if it is safe to link to from a public page."""
    gs = GlobalSettingsObject()
    return public_http_url(gs.settings.get('privacy_policy_url'))


@register.simple_tag
def cookie_policy_url():
    """The Cookie Policy URL, if it is safe to link to from a public page."""
    gs = GlobalSettingsObject()
    return public_http_url(gs.settings.get('privacy_cookie_policy_url'))


@register.simple_tag
def terms_url():
    """The Terms of Service URL, if it is safe to link to from a public page."""
    gs = GlobalSettingsObject()
    return public_http_url(gs.settings.get('privacy_terms_url'))


@register.simple_tag
def external_cmp_script():
    """Return the external CMP script URL when External CMP mode is active."""
    settings = GlobalSettingsObject().settings
    if _active_provider(settings) != ConsentProvider.EXTERNAL:
        return ''
    return public_http_url(settings.get('privacy_cmp_script_url'))


@register.inclusion_tag('eventyay/privacy/embed_placeholder.html')
def consent_embed(service, src, title='', frame_id='', frame_class='', allow='', hidden=False):
    """
    Render a third-party embed behind contextual consent.

    A placeholder is only emitted when the visitor can actually unblock it: the
    built-in banner must be active, and ``service`` must be published in the
    Klaro configuration. consent.js swaps the placeholder in once
    ``getConsent(service)`` is true, which never happens for a service Klaro
    does not know about (unregistered, disabled, or in a category that is
    switched off).

    In every other case the embed is rendered directly. With consent disabled
    there is nothing to gate on, and an external CMP does its own blocking of
    third-party frames. Emitting a placeholder there would leave the content
    permanently unreachable.
    """
    gs = GlobalSettingsObject()
    provider = gs.settings.get('privacy_consent_provider') or ConsentProvider.DISABLED
    blocked = (
        provider == ConsentProvider.KLARO
        and published_services(gs.settings).filter(name=service).exists()
    )
    return {
        'service': service,
        'src': src,
        'title': title,
        'frame_id': frame_id,
        'frame_class': frame_class,
        'allow': allow,
        'hidden': hidden,
        'blocked': blocked,
    }


@register.inclusion_tag('eventyay/privacy/consent_script.html')
def consent_script(service, src, is_async=True, defer=False):
    """
    Render an external script tag gated on Klaro consent when applicable.

    Optional scripts belonging to a published service in Klaro mode are emitted
    with ``type="text/plain"`` and ``data-name="<service>"`` so the browser does
    not fetch or execute them before consent is granted. Strictly necessary
    services, disabled mode, external CMP mode, and unpublished services render
    as normal ``<script>`` tags so scripts cannot get stuck blocked.
    """
    gs = GlobalSettingsObject()
    provider = gs.settings.get('privacy_consent_provider') or ConsentProvider.DISABLED
    safe_src = public_http_url(src)
    service_obj = (
        published_services(gs.settings).filter(name=service).first()
        if provider == ConsentProvider.KLARO
        else None
    )
    blocked = bool(service_obj and not service_obj.required)
    return {
        'service': service,
        'src': safe_src,
        'is_async': is_async,
        'defer': defer,
        'blocked': blocked,
    }
