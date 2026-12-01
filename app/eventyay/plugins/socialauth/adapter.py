import functools
import logging
from typing import cast
from urllib.parse import urlsplit

import requests
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount import app_settings
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.http import HttpRequest, HttpResponseRedirect
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from eventyay.base.auth import SPAM_ACCOUNT_ERROR
from eventyay.base.models import User
from eventyay.base.operational_logging import OUTCOME_FAILURE, is_safe_identifier, log_event
from eventyay.base.settings import GlobalSettingsObject

from .oidc import OIDC


logger = logging.getLogger(__name__)


class OIDCBackchannelSession(requests.Session):
    """Carries secrets, codes and tokens; token-endpoint ID tokens are trusted unsigned: HTTPS, no redirects."""

    def __init__(self, issuer):
        super().__init__()
        self.issuer = issuer

    def send(self, request, **kwargs):
        if urlsplit(request.url).scheme != 'https':
            raise requests.exceptions.InvalidURL('OpenID Connect requires HTTPS.')
        kwargs['allow_redirects'] = False
        response = super().send(request, **kwargs)
        if response.is_redirect:
            raise requests.exceptions.TooManyRedirects('OpenID Connect redirects are not followed.')
        if response.ok and request.url.endswith('/.well-known/openid-configuration'):
            config = response.json()
            if not self.issuer or config.get('issuer') != self.issuer:
                raise requests.exceptions.InvalidURL(
                    'OpenID Connect discovery issuer does not match the configured issuer.'
                )
            # Browsers are sent here with authorization or logout requests; do not expose them over HTTP.
            browser_urls = [config.get('authorization_endpoint'), config.get('end_session_endpoint') or 'https:']
            if any(urlsplit(str(url)).scheme != 'https' for url in browser_urls):
                raise requests.exceptions.InvalidURL('OpenID Connect requires HTTPS.')
        return response


def require_provider_enabled(request, provider):
    gs = GlobalSettingsObject()
    login_providers = gs.settings.get('login_providers', as_type=dict) or {}
    cfg = login_providers.get(provider)
    if (
        not isinstance(cfg, dict)
        or not cfg.get('state')
        or not cfg.get('client_id')
        or not cfg.get('secret')
    ):
        logger.warning('Social login attempt for unavailable provider: %s', provider)
        messages.error(request, _('This login method is not available.'))
        raise ImmediateHttpResponse(
            HttpResponseRedirect(reverse('auth.login'))
        )


def require_not_spam(request, user):
    """Reject SSO logins for accounts marked as spam before account linking."""
    if user is None or not user.pk or not user.is_spam:
        return
    logger.warning('Social login attempt for account marked as spam: %s', user.pk)
    messages.error(request, SPAM_ACCOUNT_ERROR)
    raise ImmediateHttpResponse(HttpResponseRedirect(reverse('auth.login')))


def sync_wikimedia_username(user, sociallogin):
    if sociallogin.account.provider != 'mediawiki':
        return
    extra_data = sociallogin.account.extra_data or {}
    wikimedia_username = extra_data.get('username', extra_data.get('realname', ''))
    if wikimedia_username and user.wikimedia_username != wikimedia_username:
        user.wikimedia_username = wikimedia_username
        user.save(update_fields=['wikimedia_username'])


def lookup_by_wikimedia_username(sociallogin) -> User | None:
    """Fallback lookup when the MediaWiki OAuth consumer does not return an email."""
    if sociallogin.account.provider != 'mediawiki':
        return None
    extra_data = sociallogin.account.extra_data or {}
    wikimedia_username = extra_data.get('username', '')
    if not wikimedia_username:
        return None
    rows = list(User.objects.filter(wikimedia_username=wikimedia_username)[:2])
    if len(rows) == 0:
        return None
    if len(rows) > 1:
        logger.warning(
            'Multiple users share wikimedia_username=%s; skipping fallback lookup',
            wikimedia_username,
        )
        return None
    return rows[0]


class CustomSocialAccountAdapter(DefaultSocialAccountAdapter):
    # https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy
    def get_requests_session(self):
        dj_request = cast(HttpRequest, self.request)
        site_url = dj_request.build_absolute_uri('/')
        try:
            contact = settings.ADMINS[0][1]
        except (AttributeError, IndexError):
            contact = 'webmaster@eventyay.com'
        user_agent = f'eventyay/1.0 ({site_url}; {contact})'

        match = dj_request.resolver_match
        if match and (match.url_name or '').startswith('openid_connect_'):
            app = self.get_app(dj_request, provider=match.kwargs['provider_id'])
            session = OIDCBackchannelSession(app.settings.get('issuer'))
        else:
            session = requests.Session()
        session.headers.update({'User-Agent': user_agent})
        session.request = functools.partial(session.request, timeout=app_settings.REQUESTS_TIMEOUT)
        return session

    def on_authentication_error(self, request, provider, error=None, exception=None, extra_context=None):
        log_event(
            'core',
            'auth.login',
            OUTCOME_FAILURE,
            error_code='social_error',
            backend=provider if is_safe_identifier(provider) else 'social',
        )
        logger.error('Error while authorizing with %s: %s - %s', provider, error, exception)
        raise ImmediateHttpResponse(HttpResponseRedirect(reverse('control:index')))

    def populate_user(self, request, sociallogin, data):
        # Runs while allauth builds the login, before it looks up or updates any stored account.
        if sociallogin.provider.id == OIDC:
            extra_data = sociallogin.account.extra_data or {}
            id_token, userinfo = extra_data.get('id_token') or {}, extra_data.get('userinfo')
            if (
                not id_token.get('sub')
                or id_token.get('iss') != sociallogin.provider.app.settings.get('issuer')
                or (userinfo is not None and userinfo.get('sub') != id_token['sub'])
            ):
                logger.warning('Rejected an OpenID Connect identity not matching the configured issuer')
                messages.error(request, _('This login method is not available.'))
                raise ImmediateHttpResponse(HttpResponseRedirect(reverse('auth.login')))
        return super().populate_user(request, sociallogin, data)

    def save_user(self, request, sociallogin, form=None):
        if sociallogin.provider.id == OIDC and sociallogin.account.provider != sociallogin.provider.sub_id:
            messages.error(request, _('This sign-in has expired. Please start again.'))  # issuer changed meanwhile
            raise ImmediateHttpResponse(HttpResponseRedirect(reverse('auth.login')))
        # A concurrent request for the same subject must not leave a User without its account link.
        with transaction.atomic():
            user = super().save_user(request, sociallogin, form)
            sync_wikimedia_username(user, sociallogin)
        return user

    def pre_social_login(self, request, sociallogin):
        super().pre_social_login(request, sociallogin)
        provider = sociallogin.account.provider
        require_provider_enabled(request, OIDC if provider.startswith('oidc-') else provider)

        # Email lookup failed — MediaWiki consumer likely lacks email permission.
        # Fall back to matching by wikimedia_username set on the User profile.
        if not sociallogin.is_existing:
            user = lookup_by_wikimedia_username(sociallogin)
            if user is not None:
                sociallogin.user = user
                # _did_authenticate_by_email is already None here: _lookup_by_email
                # only sets it when it finds a match, which it didn't (we're in the
                # not-existing branch).  No password-wipe risk.

        if sociallogin.is_existing:
            sync_wikimedia_username(sociallogin.user, sociallogin)

        # Runs last so it also covers the wikimedia_username fallback above.
        require_not_spam(request, getattr(sociallogin, 'user', None))
