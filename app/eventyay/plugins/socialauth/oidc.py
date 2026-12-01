import hashlib
from urllib.parse import urlsplit


OIDC = 'openid_connect'
OIDC_LABEL = 'OpenID Connect'


def oidc_provider_id(issuer: str) -> str:
    # iss + sub is the only stable OIDC identity (Core 1.0, section 5.7): links are namespaced by exact issuer.
    return 'oidc-' + hashlib.sha256(issuer.encode()).hexdigest()[:32]


def is_valid_issuer(issuer: str) -> bool:
    try:
        parts = urlsplit(issuer)
        valid_host = bool(parts.hostname) and parts.port != 0 and parts.username is None
    except ValueError:
        return False
    return parts.scheme == 'https' and valid_host and not any(c in '?#' or c.isspace() for c in issuer)


def oidc_app_defaults(config: dict) -> dict:
    issuer = config['issuer']
    # Discovery 1.0, section 4.1 builds the discovery URL; the stored issuer itself stays exact.
    server_url = issuer.removesuffix('/') + '/.well-known/openid-configuration'
    return {
        'provider_id': oidc_provider_id(issuer),
        'name': config.get('label') or OIDC_LABEL,
        'client_id': config['client_id'],
        'secret': config['secret'],
        'settings': {'issuer': issuer, 'server_url': server_url, 'oauth_pkce_enabled': True},
    }


def active_social_providers(login_providers: dict) -> set[str]:
    """SocialAccount.provider values of enabled providers; links of retired issuers are excluded."""
    return {
        oidc_provider_id(config.get('issuer', '')) if key == OIDC else key
        for key, config in login_providers.items()
        if isinstance(config, dict) and config.get('state') and config.get('client_id') and config.get('secret')
    }


def social_provider_label(provider: str, labels: dict) -> str:
    return OIDC_LABEL if provider.startswith('oidc-') else labels.get(provider, provider)
