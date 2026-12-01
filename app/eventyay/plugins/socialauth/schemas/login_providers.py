import re

from pydantic import BaseModel, ConfigDict, Field


OIDC_PROVIDER_ID_PATTERN = r'^(openid_connect|oidc-[0-9a-f]{32})$'


def is_oidc_provider_id(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(OIDC_PROVIDER_ID_PATTERN, value) is not None


def read_login_providers(global_settings) -> dict:
    """Malformed stored settings must not break native login or account pages."""
    try:
        raw = global_settings.settings.get('login_providers', as_type=dict)
    except ValueError:
        return {}
    return raw if isinstance(raw, dict) else {}


class ProviderConfig(BaseModel):
    state: bool = Field(description='State of this providers', default=False)
    client_id: str = Field(description='Client ID of this provider', default='')
    secret: str = Field(description='Secret of this provider', default='')
    is_preferred: bool = Field(description='Whether this provider is the preferred login method', default=False)


class OIDCProviderConfig(ProviderConfig):
    display_name: str = ''
    issuer: str = ''
    provider_id: str = Field(default='openid_connect', pattern=OIDC_PROVIDER_ID_PATTERN)
    app_id: int | None = None


class LoginProviders(BaseModel):
    model_config = ConfigDict(extra='forbid')

    mediawiki: ProviderConfig = Field(default_factory=ProviderConfig)
    github: ProviderConfig = Field(default_factory=ProviderConfig)
    google: ProviderConfig = Field(default_factory=ProviderConfig)
    openid_connect: OIDCProviderConfig = Field(default_factory=OIDCProviderConfig)
