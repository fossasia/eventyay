from allauth.socialaccount.models import SocialApp
from django import template
from django.conf import settings
from django.utils.text import capfirst

from eventyay.base.auth import get_auth_backends
from eventyay.base.settings import GlobalSettingsObject, global_settings_object
from eventyay.eventyay_common.services.auth_providers import (
    get_preferred_provider,
    order_login_providers,
)
from eventyay.plugins.socialauth.oidc import get_oidc_provider
from eventyay.plugins.socialauth.schemas.login_providers import LoginProviders, read_login_providers


register = template.Library()


@register.filter
def provider_label(provider, oidc_label):
    if provider == 'openid_connect':
        return oidc_label or 'OpenID Connect'
    return capfirst(provider)


@register.simple_tag(takes_context=True)
def get_login_context(context):
    """
    Return context for authentication login (main page or checkout modal) using the
    same OAuth provider config and ordering as eventyay_common.views.auth.login.
    """
    request = context.get('request')

    gs = global_settings_object(request) if request else GlobalSettingsObject()
    raw_providers = {
        key: value for key, value in read_login_providers(gs).items() if key in LoginProviders.model_fields
    }
    oidc = raw_providers.get('openid_connect')
    oidc_label = ''
    if isinstance(oidc, dict) and oidc.get('state') and oidc.get('client_id') and oidc.get('secret'):
        try:
            oidc_label = get_oidc_provider(request, 'openid_connect').name
        except SocialApp.DoesNotExist:
            raw_providers.pop('openid_connect')
    ordered = order_login_providers(raw_providers)
    enabled_providers = [(key, cfg) for key, cfg in ordered.items() if isinstance(cfg, dict) and cfg.get('state')]
    preferred_provider = get_preferred_provider(dict(enabled_providers))
    has_secondary_oauth_providers = bool(
        preferred_provider and any(k != preferred_provider for k, _ in enabled_providers)
    )

    backends = context.get('backends')
    if not backends:
        backends = list(get_auth_backends().values())

    show_login_form = any(b.visible for b in backends)
    native = next((b for b in backends if b.identifier == 'native'), None)
    show_native_login = bool(native and native.visible)

    can_reset = show_native_login and settings.EVENTYAY_PASSWORD_RESET
    can_register = show_native_login and settings.EVENTYAY_REGISTRATION

    return {
        'request': request,
        'enabled_providers': enabled_providers,
        'oidc_label': oidc_label,
        'preferred_provider': preferred_provider,
        'can_reset': can_reset,
        'can_register': can_register,
        'show_login_form': show_login_form,
        'show_native_login': show_native_login,
        'has_oauth_providers': bool(enabled_providers),
        'has_secondary_oauth_providers': has_secondary_oauth_providers,
    }
