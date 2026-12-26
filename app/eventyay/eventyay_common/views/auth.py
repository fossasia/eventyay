import base64
import json
import logging
import time
from typing import cast
from urllib.parse import quote, urlparse

import webauthn
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import (
    BACKEND_SESSION_KEY,
    authenticate,
    load_backend,
)
from django.contrib.auth import (
    login as auth_login,
)
from django.contrib.auth import (
    logout as auth_logout,
)
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView
from django_otp import match_token
from oauth2_provider.views import AuthorizationView
from webauthn.helpers import generate_challenge

from eventyay.helpers.http import redirect_to_local_url
from eventyay.base.auth import SPAM_ACCOUNT_ERROR, get_auth_backends
from eventyay.base.forms.auth import (
    PASSWORD_COMPLEXITY_ERROR,
    LoginForm,
    PasswordForgotForm,
    PasswordRecoverForm,
    RegistrationForm,
)
from eventyay.base.models import TeamInvite, U2FDevice, User, WebAuthnDevice
from eventyay.base.models.organizer_request import OrganizerRequest
from eventyay.base.operational_logging import OUTCOME_FAILURE, log_event
from eventyay.base.services.mail import SendMailException
from eventyay.base.services.teams import (
    TeamInviteError,
    accept_team_invite,
    claim_unbound_invite,
    decline_team_invite,
    get_team_invitation_url,
    get_team_invite_event_name,
    invite_belongs_to,
)
from eventyay.helpers.cookies import set_cookie_without_samesite
from eventyay.helpers.jwt_generate import generate_sso_token
from eventyay.multidomain.middlewares import get_cookie_domain


logger = logging.getLogger(__name__)


def get_used_backend(request):
    backend_str = request.session[BACKEND_SESSION_KEY]
    backend = load_backend(backend_str)
    return backend


def get_safe_next(request):
    """Return the ``next`` parameter if it is a safe local URL, otherwise the dashboard."""
    next_url = request.GET.get('next')
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts=None):
        return next_url
    return 'eventyay_common:dashboard'


def process_login(request, user, keep_logged_in, *, next_url=None):
    """
    This method allows you to return a response to a successful log-in. This will set all session values correctly
    and redirect to either the URL specified in the ``next`` parameter, or the 2FA login screen, or the dashboard.

    :return: This method returns a ``HttpResponse``.
    """
    request.session['eventyay_auth_long_session'] = settings.EVENTYAY_LONG_SESSIONS and keep_logged_in

    # Check for socialauth_next_url (from OAuth flows) first, then fall back to backend's get_next_url
    socialauth_next_url = request.session.pop('socialauth_next_url', None)
    if next_url is None:
        next_url = socialauth_next_url
    if not next_url:
        next_url = get_auth_backends()[user.auth_backend].get_next_url(request)

    if user.require_2fa:
        request.session['eventyay_auth_2fa_user'] = user.pk
        request.session['eventyay_auth_2fa_time'] = str(int(time.time()))
        twofa_url = reverse('auth.login.2fa')
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts=None):
            twofa_url += '?next=' + quote(next_url)
        return redirect(twofa_url)
    else:
        auth_login(request, user, backend='django.contrib.auth.backends.ModelBackend')
        request.session['eventyay_auth_login_time'] = int(time.time())
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts=None):
            return redirect(next_url)
        return redirect(reverse('eventyay_common:dashboard'))


def process_login_and_set_cookie(request, user, keep_logged_in):
    """
    Process user login and set a JWT cookie.
    """
    # Perform login logic (e.g., set session, authenticate user)
    response = process_login(request, user, keep_logged_in)

    # Generate JWT token
    response = set_cookie_after_logged_in(request, response)
    return response


def set_cookie_after_logged_in(request, response):
    if response.status_code == 302 and request.user.is_authenticated:
        # Set JWT as a cookie in the response
        token = generate_sso_token(request.user)
        set_cookie_without_samesite(
            request,
            response,
            'sso_token',
            token,
            max_age=settings.CSRF_COOKIE_AGE,
            domain=get_cookie_domain(request),
            path=settings.CSRF_COOKIE_PATH,
            secure=request.scheme == 'https',
            httponly=True,
        )
    return response


def login(request):
    """
    Render and process a most basic login form. Takes an URL as GET
    parameter "next" for redirection after successful login
    """
    ctx = {}
    backenddict = get_auth_backends()
    backends = sorted(backenddict.values(), key=lambda b: (b.identifier != 'native', b.verbose_name))
    for b in backends:
        u = b.request_authenticate(request)
        if u and u.auth_backend == b.identifier:
            return process_login_and_set_cookie(request, u, False)
        b.url = b.authentication_url(request)

    backend = backenddict.get(request.GET.get('backend', 'native'), backends[0])
    if not backend.visible:
        backend = [b for b in backends if b.visible][0]
    if request.user.is_authenticated:
        next_url = backend.get_next_url(request) or 'eventyay_common:dashboard'
        if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts=None):
            return redirect(next_url)
        return redirect(reverse('eventyay_common:dashboard'))
    if request.method == 'POST':
        form = LoginForm(backend=backend, data=request.POST, request=request)
        if form.is_valid() and form.user_cache and form.user_cache.auth_backend == backend.identifier:
            return process_login_and_set_cookie(
                request, form.user_cache, form.cleaned_data.get('keep_logged_in', False)
            )
    else:
        form = LoginForm(backend=backend, request=request)
    ctx['form'] = form
    ctx['can_register'] = settings.EVENTYAY_REGISTRATION
    ctx['can_reset'] = settings.EVENTYAY_PASSWORD_RESET
    ctx['backends'] = backends
    ctx['backend'] = backend

    return render(request, 'eventyay_common/auth/login.html', ctx)


def logout(request):
    """
    Log the user out of the current session, then redirect to login page.
    """
    auth_logout(request)
    request.session['eventyay_auth_login_time'] = 0
    next = reverse('auth.login')
    if 'next' in request.GET and url_has_allowed_host_and_scheme(request.GET.get('next'), allowed_hosts=None):
        next += '?next=' + quote(request.GET.get('next'))
    if 'back' in request.GET and url_has_allowed_host_and_scheme(request.GET.get('back'), allowed_hosts=None):
        return redirect(request.GET.get('back'))
    return redirect(next)




def _invite_registration_form(request, invite):
    form = RegistrationForm(
        data=request.POST if request.method == 'POST' else None,
        initial={'email': invite.email},
        request=request,
    )
    form.fields['email'].disabled = True
    return form


def _respond_to_invite(request, invite):
    action = request.POST.get('action')
    try:
        if action == 'accept':
            accept_team_invite(invite, request.user)
        elif action == 'decline':
            decline_team_invite(invite, request.user)
        else:
            messages.error(request, _('Please accept or decline the invitation.'))
            return redirect_to_local_url(request.path)
    except TeamInviteError as e:
        messages.error(request, str(e))
        return redirect('eventyay_common:dashboard')

    if action == 'accept':
        messages.success(request, _('You are now part of the team "{}".').format(invite.team.name))
        if invite.team.teamshifts_role:
            return redirect(get_team_invitation_url(invite.team))
        return redirect('eventyay_common:dashboard')
    messages.info(request, _('You have declined the invitation to join the team "{}".').format(invite.team.name))
    return redirect('eventyay_common:dashboard')


def invite(request: HttpRequest, token):
    """
    Show a team invitation and let its recipient accept or decline it.

    People without an account register first; registering does not accept the invitation.
    """
    try:
        inv = TeamInvite.all_objects.select_related('team__organizer', 'user').get(token=token)
    except TeamInvite.DoesNotExist:
        messages.error(
            request,
            _(
                'You used an invalid link. Please copy the link from your email to the address bar '
                'and make sure it is correct and that the link has not been used before.'
            ),
        )
        return redirect('auth.login')

    ctx = {
        'invite': inv,
        'team': inv.team,
        'event_name': get_team_invite_event_name(inv.team),
    }
    if inv.state in (TeamInvite.State.ACCEPTED, TeamInvite.State.DECLINED) or inv.is_expired:
        return render(request, 'eventyay_common/auth/invite_closed.html', ctx, status=410)

    if request.user.is_authenticated:
        if inv.team.members.filter(pk=request.user.pk).exists():
            messages.error(
                request,
                _('You cannot accept the invitation for "{}" as you already are part of this team.').format(
                    inv.team.name
                ),
            )
            return redirect('eventyay_common:dashboard')
        claim_unbound_invite(inv, request.user)
        if not invite_belongs_to(inv, request.user):
            ctx['logout_url'] = f'{reverse("eventyay_common:auth.logout")}?next={quote(request.path)}'
            return render(request, 'eventyay_common/auth/invite_wrong_account.html', ctx, status=403)
        if request.method == 'POST':
            return _respond_to_invite(request, inv)
        return render(request, 'eventyay_common/auth/invite_respond.html', ctx)

    if inv.user_id or User.objects.filter(email__iexact=inv.email).exists():
        return redirect(f'{reverse("auth.login")}?next={quote(request.path)}')

    if 'native' not in get_auth_backends():
        raise PermissionDenied('Invites are disabled')

    form = _invite_registration_form(request, inv)
    if request.method == 'POST':
        with transaction.atomic():
            if form.is_valid():
                user = User.objects.create_user(
                    form.cleaned_data['email'],
                    form.cleaned_data['password'],
                    locale=request.LANGUAGE_CODE,
                    timezone=request.timezone if hasattr(request, 'timezone') else settings.TIME_ZONE,
                )
                user = authenticate(
                    request=request,
                    email=user.email,
                    password=form.cleaned_data['password'],
                )
                user.log_action('eventyay.eventyay_common.auth.user.created', user=user)
                auth_login(request, user)
                request.session['eventyay_auth_login_time'] = int(time.time())
                request.session['eventyay_auth_long_session'] = (
                    settings.EVENTYAY_LONG_SESSIONS and form.cleaned_data.get('keep_logged_in', False)
                )
                inv.user = user
                inv.save(update_fields=['user'])
                messages.success(
                    request,
                    _('Welcome to eventyay! Please accept or decline your invitation to the team "{}".').format(
                        inv.team.name
                    ),
                )
                return redirect_to_local_url(request.path)
    ctx['form'] = form
    ctx['password_requirement'] = PASSWORD_COMPLEXITY_ERROR
    pw_errors = form.errors.get('password', []) if form.is_bound else []
    ctx['show_password_requirement_help'] = not any(str(e) == str(PASSWORD_COMPLEXITY_ERROR) for e in pw_errors)
    return render(request, 'eventyay_common/auth/invite.html', ctx)


class RepeatedResetDenied(Exception):  # NOQA: N818
    pass


class Forgot(TemplateView):
    template_name = 'eventyay_common/auth/forgot.html'

    def dispatch(self, request, *args, **kwargs):
        if not settings.EVENTYAY_PASSWORD_RESET or 'native' not in get_auth_backends():
            raise PermissionDenied('Password reset is disabled')
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect(get_safe_next(request))
        return super().get(request, *args, **kwargs)

    def post(self, request: HttpRequest, *args, **kwargs):
        if self.form.is_valid():
            email = self.form.cleaned_data['email']
            has_redis = settings.HAS_REDIS
            try:
                send_password_reset(email, has_redis, request)
            except User.DoesNotExist:
                logger.warning('Password reset for unregistered e-mail "%s" requested.', email)
            except SendMailException:
                logger.exception('Sending password reset e-mail to "%s" failed.', email)
            except RepeatedResetDenied:
                logger.info('Password reset for "%s" denied due to repeated requests.', email)

            finally:
                msg = (
                    _(
                        'If the address is registered to valid account, then we have sent you an e-mail containing '
                        'further instructions. Please note that we will send at most one email every 24 hours.'
                    )
                    if has_redis
                    else _(
                        'If the address is registered to valid account, then we have sent you an e-mail containing '
                        'further instructions.'
                    )
                )
                messages.info(request, msg)
            return redirect('eventyay_common:auth.forgot')
        return self.get(request, *args, **kwargs)

    @cached_property
    def form(self):
        data = self.request.POST if self.request.method == 'POST' else None
        return PasswordForgotForm(data=data, request=self.request)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['form'] = self.form
        return context


def get_organizer_onboarding(user: User) -> OrganizerRequest | None:
    if user.has_usable_password() or not user.is_active or user.is_spam:
        return None
    onboarding = OrganizerRequest.objects.filter(
        user=user, new_account=True, status=OrganizerRequest.Status.APPROVED,
        organizer__isnull=False,
    ).select_related('organizer').first()
    if onboarding and user.teams.filter(organizer=onboarding.organizer).exists():
        return onboarding
    return None


class Recover(TemplateView):
    template_name = 'eventyay_common/auth/recover.html'

    error_messages = {
        'invalid': _(
            'You clicked on an invalid link. Please check that you copied the full '
            'web address into your address bar. Please note that the link is only valid '
            'for three days and that the link can only be used once.'
        ),
        'unknownuser': _('We were unable to find the user you requested a new password for.'),
    }

    def dispatch(self, request, *args, **kwargs):
        if not settings.EVENTYAY_PASSWORD_RESET or 'native' not in get_auth_backends():
            raise PermissionDenied('Registration is disabled')
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect(get_safe_next(request))
        try:
            user = User.objects.get(id=self.request.GET.get('id'), auth_backend='native')
        except User.DoesNotExist:
            return self.invalid('unknownuser')
        if not default_token_generator.check_token(user, self.request.GET.get('token')):
            return self.invalid('invalid')
        return super().get(request, *args, onboarding=get_organizer_onboarding(user), **kwargs)

    def invalid(self, msg):
        messages.error(self.request, self.error_messages[msg])
        return redirect('eventyay_common:auth.forgot')

    def post(self, request, *args, **kwargs):
        if self.form.is_valid():
            try:
                user = User.objects.get(id=self.request.GET.get('id'), auth_backend='native')
            except User.DoesNotExist:
                return self.invalid('unknownuser')
            if not default_token_generator.check_token(user, self.request.GET.get('token')):
                return self.invalid('invalid')
            onboarding = get_organizer_onboarding(user)
            user.set_password(self.form.cleaned_data['password'])
            user.save()
            if onboarding:
                user.log_action('eventyay.eventyay_common.auth.user.forgot_password.recovered')
                return process_login(
                    request, user, keep_logged_in=False,
                    next_url=reverse('control:organizer', kwargs={'organizer': onboarding.organizer.slug}),
                )
            messages.success(request, _('You can now login using your new password.'))
            user.log_action('eventyay.eventyay_common.auth.user.forgot_password.recovered')
            return redirect('auth.login')
        else:
            return self.get(request, *args, **kwargs)

    @cached_property
    def form(self):
        return PasswordRecoverForm(
            data=self.request.POST if self.request.method == 'POST' else None,
            user_id=self.request.GET.get('id'),
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['form'] = self.form
        return context


def get_u2f_appid(request):
    return settings.SITE_URL


def get_webauthn_rp_id(request):
    return urlparse(settings.SITE_URL).hostname


def _is_valid_credential_id(cred_id: object) -> bool:
    """Return whether *cred_id* is a non-empty, NUL-free, UTF-8-encodable string."""
    if not isinstance(cred_id, str) or not cred_id or '\x00' in cred_id:
        return False
    try:
        cred_id.encode('utf-8')
    except UnicodeEncodeError:
        return False
    return True


def verify_webauthn_login(request: HttpRequest, user: User, raw_response: str) -> bool:
    """Verify a JSON-encoded WebAuthn or legacy U2F assertion response."""
    if 'webauthn_challenge' not in request.session:
        return False

    try:
        resp = json.loads(raw_response)
    except (json.JSONDecodeError, ValueError, RecursionError):
        return False

    if not isinstance(resp, dict):
        return False

    challenge = request.session['webauthn_challenge']
    cred_id = resp.get('id')
    if cred_id is not None and not _is_valid_credential_id(cred_id):
        return False
    device = WebAuthnDevice.objects.filter(user=user, credential_id=cred_id).first() if cred_id is not None else None
    devices = [device] if device is not None else U2FDevice.objects.filter(user=user)

    for d in devices:
        credential_current_sign_count = d.sign_count if isinstance(d, WebAuthnDevice) else 0
        try:
            webauthn_assertion_response = webauthn.verify_authentication_response(
                credential=resp,
                expected_challenge=base64.b64decode(challenge),
                expected_rp_id=get_webauthn_rp_id(request),
                expected_origin=settings.SITE_URL,
                credential_public_key=d.webauthnpubkey,
                credential_current_sign_count=credential_current_sign_count,
            )
            sign_count = webauthn_assertion_response.new_sign_count
            if sign_count < credential_current_sign_count:
                raise Exception('Possible replay attack, sign count not higher')
        except Exception:
            if isinstance(d, U2FDevice):
                try:
                    webauthn_assertion_response = webauthn.verify_authentication_response(
                        credential=resp,
                        expected_challenge=base64.b64decode(challenge),
                        expected_rp_id=get_u2f_appid(request),
                        expected_origin=settings.SITE_URL,
                        credential_public_key=d.webauthnpubkey,
                        credential_current_sign_count=credential_current_sign_count,
                    )
                    if webauthn_assertion_response.new_sign_count < 1:
                        raise Exception('Possible replay attack, sign count set')
                except Exception:
                    logger.exception('U2F login failed')
                else:
                    request.session.pop('webauthn_challenge', None)
                    return True
            else:
                logger.exception('Webauthn login failed')
        else:
            if isinstance(d, WebAuthnDevice):
                d.sign_count = sign_count
                d.save()
            request.session.pop('webauthn_challenge', None)
            return True

    return False


class Login2FAView(TemplateView):
    template_name = 'eventyay_common/auth/login_2fa.html'

    @property
    def app_id(self):
        return get_u2f_appid(self.request)

    def dispatch(self, request, *args, **kwargs):
        fail = False
        if 'eventyay_auth_2fa_user' not in request.session:
            fail = True
        else:
            try:
                self.user = User.objects.get(pk=request.session['eventyay_auth_2fa_user'], is_active=True)
            except User.DoesNotExist:
                fail = True
        logintime = int(request.session.get('eventyay_auth_2fa_time', '1'))
        if time.time() - logintime > 300:
            fail = True
        if fail:
            messages.error(request, _('Please try again.'))
            return redirect('auth.login')
        if self.user.is_spam:
            # The account was suspended after the password step (or after confirming
            # its email); a correct second factor must not sign it in.
            request.session.pop('eventyay_auth_2fa_user', None)
            request.session.pop('eventyay_auth_2fa_time', None)
            messages.error(request, SPAM_ACCOUNT_ERROR)
            return redirect('auth.login')
        return super().dispatch(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        token = request.POST.get('token', '').strip().replace(' ', '')

        valid = False
        if 'webauthn_challenge' in self.request.session and token.startswith('{'):
            valid = verify_webauthn_login(self.request, self.user, self.request.POST.get('token', ''))
        else:
            valid = match_token(self.user, token)

        if valid:
            auth_login(request, self.user, backend='django.contrib.auth.backends.ModelBackend')
            request.session['eventyay_auth_login_time'] = int(time.time())
            del request.session['eventyay_auth_2fa_user']
            del request.session['eventyay_auth_2fa_time']
            if 'next' in request.GET and url_has_allowed_host_and_scheme(request.GET.get('next'), allowed_hosts=None):
                response = redirect(request.GET.get('next'))
            else:
                response = redirect(reverse('eventyay_common:dashboard'))
            # Same cookie a login without a second factor gets from set_cookie_after_logged_in.
            return set_cookie_after_logged_in(request, response)
        else:
            log_event('core', 'auth.login', OUTCOME_FAILURE, error_code='2fa_failed', user_id=getattr(self.user, 'pk', None))
            messages.error(request, _('Invalid code, please try again.'))
            retry_url = reverse('auth.login.2fa')
            next_url = request.GET.get('next')
            if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts=None):
                retry_url += '?next=' + quote(next_url)
            return redirect(retry_url)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data()
        if 'webauthn_challenge' in self.request.session:
            del self.request.session['webauthn_challenge']
        challenge = generate_challenge()
        self.request.session['webauthn_challenge'] = base64.b64encode(challenge).decode()
        devices = [
            device.webauthndevice for device in WebAuthnDevice.objects.filter(confirmed=True, user=self.user)
        ] + [device.webauthndevice for device in U2FDevice.objects.filter(confirmed=True, user=self.user)]
        if devices:
            auth_options = webauthn.generate_authentication_options(
                rp_id=get_webauthn_rp_id(self.request),
                challenge=challenge,
                allow_credentials=devices,
            )
            j = json.loads(webauthn.options_to_json(auth_options))
            j['extensions'] = {'appid': get_u2f_appid(self.request)}
            ctx['jsondata'] = json.dumps(j)
        return ctx

    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)


class CustomAuthorizationView(AuthorizationView):
    """
    Override the AuthorizationView to set a JWT cookie after successful login.
    """

    def get(self, request, *args, **kwargs):
        # Call the parent method to handle the standard authorization flow
        response = super().get(request, *args, **kwargs)
        # Check if the response is a redirect, which indicates a successful login
        if response.status_code == 302 and request.user.is_authenticated:
            # Set JWT as a cookie in the response
            token = generate_sso_token(request.user)
            set_cookie_without_samesite(
                request,
                response,
                'sso_token',
                token,
                max_age=settings.CSRF_COOKIE_AGE,
                domain=get_cookie_domain(request),
                path=settings.CSRF_COOKIE_PATH,
                secure=request.scheme == 'https',
                httponly=True,
            )
        return response


# Possible errors:
# - User.DoesNotExist
# - RepeatedResetDenied
# - SendMailException
def send_password_reset(email: str, has_redis: bool, request: HttpRequest):
    user = cast(User, User.objects.get(email__iexact=email))

    if has_redis:
        from django_redis import get_redis_connection

        rc = get_redis_connection('redis')
        if rc.exists(f'eventyay_pwreset_{user.id}'):
            user.log_action('eventyay.eventyay_common.auth.user.forgot_password.denied.repeated')
            raise RepeatedResetDenied()
        else:
            rc.setex(f'eventyay_pwreset_{user.id}', 3600 * 24, '1')

    user.send_password_reset(request)
    logger.info('Sent email for password reset to "%s"', email)
    user.log_action('eventyay.eventyay_common.auth.user.forgot_password.mail_sent')
