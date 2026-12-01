"""Managed OIDC uses Allauth's OAuth flow with runtime transport and state checks."""

import json
import logging
from hashlib import sha256
from urllib.parse import urlsplit

import requests
from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.models import SocialAccount, SocialApp
from allauth.socialaccount.providers.oauth2.client import OAuth2Error
from allauth.socialaccount.providers.oauth2.views import OAuth2CallbackView, OAuth2LoginView
from allauth.socialaccount.providers.openid_connect.provider import OpenIDConnectProvider
from allauth.socialaccount.providers.openid_connect.views import OpenIDConnectOAuth2Adapter
from allauth.socialaccount.views import signup
from django.contrib import messages
from django.contrib.auth.decorators import login_not_required
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import IntegrityError, transaction
from django.db.transaction import TransactionManagementError
from django.http import Http404
from django.shortcuts import redirect
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _

from eventyay.base.settings import GlobalSettingsObject_SettingsStore

from .schemas.login_providers import is_oidc_provider_id


logger = logging.getLogger(__name__)


APP_STATE = 'oidc_app'
PENDING_SIGNUP = 'socialaccount_sociallogin'
OIDC = 'openid_connect'


def validate_issuer(issuer):
    try:
        URLValidator(schemes=['https'])(issuer)
        parsed = urlsplit(issuer)
        if parsed.port == 0 or parsed.username is not None or '?' in issuer or '#' in issuer:
            raise ValueError
    except (ValidationError, ValueError):
        raise ValidationError(_('Enter a valid HTTPS issuer URL.')) from None


def namespace(issuer, client_id):
    return 'oidc-' + sha256(json.dumps([issuer, client_id]).encode()).hexdigest()[:32]


def get_oidc_provider(request, provider_id, client_id=None):
    raw = (
        GlobalSettingsObject_SettingsStore.objects.filter(key='login_providers').values_list('value', flat=True).first()
    )
    try:
        data = json.loads(raw) if raw is not None else None
    except ValueError as exc:
        raise SocialApp.DoesNotExist from exc
    config = data.get(OIDC) if isinstance(data, dict) else None
    if not isinstance(config, dict) or config.get('state') is not True:
        raise SocialApp.DoesNotExist
    if provider_id == OIDC:
        provider_id = config.get('provider_id')
    if not is_oidc_provider_id(provider_id) or provider_id != config.get('provider_id'):
        raise SocialApp.DoesNotExist
    apps = get_adapter().list_apps(None, provider=provider_id)
    matches = [app for app in apps if (app.provider_id or app.provider) == provider_id]
    if len(matches) != 1:
        raise SocialApp.DoesNotExist
    app = matches[0]
    if (
        not app.pk
        or app.provider != OIDC
        or not isinstance(app.settings, dict)
        or app.pk != config.get('app_id')
        or not app.client_id
        or not app.secret
        or (client_id is not None and app.client_id != client_id)
    ):
        raise SocialApp.DoesNotExist
    return ManagedOIDCProvider(request, app=app)


class OIDCRequestsSession(requests.Session):
    def send(self, request, **kwargs):
        if urlsplit(request.url).scheme != 'https':
            raise requests.exceptions.InvalidURL('OIDC requests require HTTPS.')
        return super().send(request, **kwargs)

    def rebuild_auth(self, prepared_request, response):
        # Requests strips Authorization, but a 307/308 can retain the POST body.
        if prepared_request.body and self.should_strip_auth(response.request.url, prepared_request.url):
            raise requests.exceptions.InvalidURL('An OIDC redirect cannot forward credentials across origins.')
        super().rebuild_auth(prepared_request, response)


class ManagedOIDCAdapter(OpenIDConnectOAuth2Adapter):
    @cached_property
    def provider(self):
        return get_adapter().get_provider(self.request, self.provider_id)

    def get_provider(self):
        return self.provider

    @cached_property
    def openid_config(self):
        issuer = self.provider.app.settings['server_url']
        validate_issuer(issuer)
        with get_adapter().get_requests_session() as session:
            response = session.get(self.provider.server_url)
            response.raise_for_status()
            config = response.json()
        if not isinstance(config, dict) or config.get('issuer') != issuer:
            raise OAuth2Error('The discovery issuer does not match the configured issuer.')
        for key in ('authorization_endpoint', 'token_endpoint', 'userinfo_endpoint', 'jwks_uri'):
            if key in config:
                url = config[key]
                parsed = urlsplit(url) if isinstance(url, str) else None
                if (
                    not parsed
                    or parsed.scheme != 'https'
                    or not parsed.hostname
                    or parsed.username is not None
                    or parsed.port == 0
                    or '#' in url
                    or any(char.isspace() for char in url)
                ):
                    raise OAuth2Error('OIDC endpoints require HTTPS.')
        methods = config.get('token_endpoint_auth_methods_supported', [])
        if not isinstance(methods, list):
            raise OAuth2Error('Invalid token authentication methods.')
        return config


class ManagedOIDCProvider(OpenIDConnectProvider):
    package = 'allauth.socialaccount.providers.openid_connect'
    oauth2_adapter_class = ManagedOIDCAdapter
    supports_token_authentication = False

    @property
    def server_url(self):
        return self.app.settings['server_url'].removesuffix('/') + '/.well-known/openid-configuration'

    def get_oauth2_adapter(self, request):
        adapter = super().get_oauth2_adapter(request)
        adapter.provider = self
        return adapter

    def stash_redirect_state(self, request, *args, **kwargs):
        return super().stash_redirect_state(request, *args, **kwargs, oidc_app=self.app.pk)

    def serialize(self):
        return {**super().serialize(), 'id': self.sub_id}

    def extract_uid(self, data):
        return (data.get('userinfo') or data['id_token'])['sub']

    def sociallogin_from_response(self, request, response):
        subjects = [claims.get('sub') if isinstance(claims, dict) else None for claims in response.values()]
        if not subjects or any(
            not isinstance(sub, str)
            or not sub
            or len(sub) > SocialAccount._meta.get_field('uid').max_length
            or '\x00' in sub
            or sub != subjects[0]
            for sub in subjects
        ):
            raise OAuth2Error('Invalid or inconsistent OIDC subjects.')
        return super().sociallogin_from_response(request, response)


class ManagedOIDCCallback(OAuth2CallbackView):
    def _get_state(self, request, provider):
        state, response = super()._get_state(request, provider)
        if response is None and (state.get(APP_STATE) != provider.app.pk or state.get('process') == 'connect'):
            return None, oidc_error(request)
        return state, response


def oidc_error(request, cause=None):
    if cause is not None:
        logger.warning('OpenID Connect sign-in failed (%s)', type(cause).__name__)
    messages.error(request, _('OpenID Connect sign-in could not be completed. Please start again.'))
    return redirect('auth.login')


@login_not_required
def oidc_login(request, provider_id):
    try:
        return OAuth2LoginView.adapter_view(ManagedOIDCAdapter(request, provider_id))(request)
    except SocialApp.DoesNotExist as exc:
        raise Http404 from exc
    except (OAuth2Error, requests.RequestException, ValidationError, KeyError, ValueError, TypeError) as exc:
        return oidc_error(request, exc)


@login_not_required
def oidc_callback(request, provider_id):
    try:
        with transaction.atomic():
            return ManagedOIDCCallback.adapter_view(ManagedOIDCAdapter(request, provider_id))(request)
    except SocialApp.DoesNotExist as exc:
        if is_oidc_provider_id(provider_id) and request.GET.get('state'):
            return oidc_error(request)
        raise Http404 from exc
    except TransactionManagementError as exc:
        # User.save() retries an IntegrityError before Django can roll it back.
        if not isinstance(exc.__cause__, IntegrityError):
            raise
        return oidc_error(request)
    except (
        IntegrityError,
        OAuth2Error,
        requests.RequestException,
        ValidationError,
        KeyError,
        ValueError,
        TypeError,
    ) as exc:
        return oidc_error(request, exc)


@login_not_required
def social_signup(request):
    pending = request.session.get(PENDING_SIGNUP)
    stored_provider = pending.get('provider') if isinstance(pending, dict) else None
    if not isinstance(stored_provider, dict) or not is_oidc_provider_id(stored_provider.get('id')):
        try:
            return signup(request)
        except SocialApp.DoesNotExist:
            return expired_signup(request)
    try:
        with transaction.atomic():
            account = pending['account']
            provider = get_oidc_provider(request, stored_provider['id'])
            if account['provider'] == provider.sub_id and pending.get('state', {}).get(APP_STATE) == provider.app.pk:
                return signup(request)
    except (IntegrityError, SocialApp.DoesNotExist, KeyError):
        pass
    except TransactionManagementError as exc:
        if not isinstance(exc.__cause__, IntegrityError):
            raise
    return expired_signup(request)


def expired_signup(request):
    request.session.pop(PENDING_SIGNUP, None)
    messages.error(request, _('This sign-in has expired. Please start again.'))
    return redirect('auth.login')
