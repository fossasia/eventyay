from pydantic import BaseModel, ConfigDict, Field


class ProviderConfig(BaseModel):
    state: bool = Field(description='State of this providers', default=False)
    client_id: str = Field(description='Client ID of this provider', default='')
    secret: str = Field(description='Secret of this provider', default='')
    is_preferred: bool = Field(description='Whether this provider is the preferred login method', default=False)


class OIDCProviderConfig(ProviderConfig):
    issuer: str = Field(description='Exact issuer identifier of the OpenID Connect provider', default='')
    label: str = Field(description='Optional login button label', default='')


class LoginProviders(BaseModel):
    model_config = ConfigDict(extra='forbid')

    mediawiki: ProviderConfig = Field(default_factory=ProviderConfig)
    github: ProviderConfig = Field(default_factory=ProviderConfig)
    google: ProviderConfig = Field(default_factory=ProviderConfig)
    openid_connect: OIDCProviderConfig = Field(default_factory=OIDCProviderConfig)
